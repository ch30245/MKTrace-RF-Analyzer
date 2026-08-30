from __future__ import annotations

from abc import ABC, abstractmethod
from copy import deepcopy
from dataclasses import dataclass
import hashlib
from typing import Any, Callable

from .models import (
    AnalyzerIdentity,
    CalibrationConfig,
    CalibrationMethod,
    CalSet,
    RawStandardMeasurement,
    VerificationResult,
)


@dataclass(frozen=True)
class AnalyzerCapabilities:
    supported_methods: frozenset[CalibrationMethod]
    supports_analyzer_resident: bool
    supports_host_side: bool
    ecal_protocol_name: str | None = None

    @property
    def supports_ecal(self) -> bool:
        return CalibrationMethod.ECAL in self.supported_methods and bool(self.ecal_protocol_name)


class ECalProtocol(ABC):
    """Vendor/protocol-specific E-Cal boundary.

    E-Cal may only be exposed when an adapter supplies this boundary and reports
    its protocol name through capabilities.
    """

    @abstractmethod
    def acquire(self, config: CalibrationConfig) -> RawStandardMeasurement:
        raise NotImplementedError


class NetworkAnalyzerAdapter(ABC):
    """Vendor-neutral calibration operations.

    Implementations own transport and vendor command details.  This project only
    ships a fake implementation; hardware adapters require separate approval.
    """

    ecal_protocol: ECalProtocol | None = None

    @abstractmethod
    def identity(self) -> AnalyzerIdentity:
        raise NotImplementedError

    @abstractmethod
    def capabilities(self) -> AnalyzerCapabilities:
        raise NotImplementedError

    @abstractmethod
    def snapshot_state(self) -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def begin_calibration(self, config: CalibrationConfig) -> None:
        raise NotImplementedError

    @abstractmethod
    def measure_standard(self, standard_id: str, config: CalibrationConfig) -> RawStandardMeasurement:
        raise NotImplementedError

    @abstractmethod
    def verify(self, calset: CalSet) -> VerificationResult:
        raise NotImplementedError

    @abstractmethod
    def apply_analyzer_resident(self, calset: CalSet) -> None:
        raise NotImplementedError

    @abstractmethod
    def apply_host_side(self, calset: CalSet) -> None:
        raise NotImplementedError

    @abstractmethod
    def abort(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def restore_state(self, snapshot: dict[str, Any]) -> None:
        raise NotImplementedError


def _fake_measurement(standard_id: str, config: CalibrationConfig) -> RawStandardMeasurement:
    digest = hashlib.sha256(standard_id.encode("utf-8")).digest()
    base = (digest[0] + 1) / 512.0
    samples = tuple((base + index / 1000.0, -(base / 10.0)) for index, _ in enumerate(config.sweep.frequency_grid_hz))
    return RawStandardMeasurement(
        standard_id=standard_id,
        ports=config.sweep.ports,
        frequency_grid_hz=config.sweep.frequency_grid_hz,
        samples_ri=samples,
    )


class FakeECalProtocol(ECalProtocol):
    protocol_name = "fake-ecal-protocol-v1"

    def acquire(self, config: CalibrationConfig) -> RawStandardMeasurement:
        return _fake_measurement("ecal_module", config)


class FakeNetworkAnalyzerAdapter(NetworkAnalyzerAdapter):
    """Deterministic simulator.  It performs no network or hardware I/O."""

    def __init__(
        self,
        *,
        supports_ecal: bool = True,
        verification_passes: bool = True,
        fail_on_standard: str | None = None,
        fail_on_apply: bool = False,
        on_measure: Callable[[str], None] | None = None,
    ) -> None:
        self._identity = AnalyzerIdentity("MKTrace", "SIM-NA", "SIM0001", "sim-1.0")
        methods = {
            CalibrationMethod.SOLT_UNKNOWN_THRU,
            CalibrationMethod.TRL,
            CalibrationMethod.LRM,
        }
        self.ecal_protocol = FakeECalProtocol() if supports_ecal else None
        if supports_ecal:
            methods.add(CalibrationMethod.ECAL)
        self._capabilities = AnalyzerCapabilities(
            supported_methods=frozenset(methods),
            supports_analyzer_resident=True,
            supports_host_side=True,
            ecal_protocol_name=(self.ecal_protocol.protocol_name if self.ecal_protocol else None),
        )
        self.state: dict[str, Any] = {
            "sweep_mode": "continuous",
            "active_calset": "factory-default",
            "ports": (1, 2),
            "frequency_grid_hz": (1.0e9, 2.0e9),
        }
        self.verification_passes = verification_passes
        self.fail_on_standard = fail_on_standard
        self.fail_on_apply = fail_on_apply
        self.on_measure = on_measure
        self.abort_called = False
        self.restore_count = 0
        self.applied_record_id: str | None = None

    def identity(self) -> AnalyzerIdentity:
        return self._identity

    def capabilities(self) -> AnalyzerCapabilities:
        return self._capabilities

    def snapshot_state(self) -> dict[str, Any]:
        return deepcopy(self.state)

    def begin_calibration(self, config: CalibrationConfig) -> None:
        self.state.update(
            sweep_mode="calibration-simulation",
            ports=config.sweep.ports,
            frequency_grid_hz=config.sweep.frequency_grid_hz,
        )

    def measure_standard(self, standard_id: str, config: CalibrationConfig) -> RawStandardMeasurement:
        if self.on_measure:
            self.on_measure(standard_id)
        if self.fail_on_standard == standard_id:
            raise RuntimeError(f"Synthetic acquisition failure at {standard_id}")
        return _fake_measurement(standard_id, config)

    def verify(self, calset: CalSet) -> VerificationResult:
        metric = 0.012 if self.verification_passes else 0.250
        return VerificationResult(
            passed=self.verification_passes,
            metrics={"simulated_residual": metric},
            limits={"simulated_residual": 0.050},
            evidence_reference="SIMULATED verification evidence; not valid for hardware",
        )

    def apply_analyzer_resident(self, calset: CalSet) -> None:
        self.state["active_calset"] = calset.record_id
        if self.fail_on_apply:
            raise RuntimeError("Synthetic apply failure")
        self.applied_record_id = calset.record_id

    def apply_host_side(self, calset: CalSet) -> None:
        if self.fail_on_apply:
            raise RuntimeError("Synthetic apply failure")
        self.applied_record_id = calset.record_id

    def abort(self) -> None:
        self.abort_called = True

    def restore_state(self, snapshot: dict[str, Any]) -> None:
        self.state = deepcopy(snapshot)
        self.restore_count += 1
