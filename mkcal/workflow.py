from __future__ import annotations

from dataclasses import replace
import math
import threading
from typing import Callable
from uuid import uuid4

from .adapter import NetworkAnalyzerAdapter
from .models import (
    AuditEntry,
    CalibrationConfig,
    CalibrationMethod,
    CalSet,
    CorrectionMode,
    SolverEvidence,
    WorkflowState,
    utc_now,
)
from .storage import CalSetLibrary
from .solver import CorrectionSolver


class WorkflowError(RuntimeError):
    pass


class WorkflowValidationError(WorkflowError):
    pass


STANDARD_SEQUENCE: dict[CalibrationMethod, tuple[str, ...]] = {
    CalibrationMethod.ECAL: ("ecal_module",),
    CalibrationMethod.SOLT_UNKNOWN_THRU: (
        "port_1_open",
        "port_1_short",
        "port_1_load",
        "port_2_open",
        "port_2_short",
        "port_2_load",
        "unknown_thru",
    ),
    CalibrationMethod.TRL: ("thru", "reflect_port_1", "reflect_port_2", "line"),
    CalibrationMethod.LRM: ("line", "reflect_port_1", "reflect_port_2", "match_port_1", "match_port_2"),
}


class CalibrationWorkflow:
    """State machine coordinating acquisition evidence, verification, and apply."""

    def __init__(
        self,
        adapter: NetworkAnalyzerAdapter,
        library: CalSetLibrary,
        solver: CorrectionSolver | None = None,
    ) -> None:
        self.adapter = adapter
        self.library = library
        self.solver = solver
        self.state = WorkflowState.IDLE
        self.current_calset: CalSet | None = None
        self.saved_path = None
        self.last_error = ""
        self._abort_requested = threading.Event()

    @property
    def ecal_enabled(self) -> bool:
        capabilities = self.adapter.capabilities()
        return capabilities.supports_ecal and self.adapter.ecal_protocol is not None

    def validate(self, config: CalibrationConfig) -> None:
        errors: list[str] = []
        if not config.name.strip():
            errors.append("CalSet name is required")
        if not config.sweep.ports or len(set(config.sweep.ports)) != len(config.sweep.ports):
            errors.append("Ports must be unique and non-empty")
        if any(port <= 0 for port in config.sweep.ports):
            errors.append("Ports must be positive")
        grid = config.sweep.frequency_grid_hz
        if len(grid) < 2 or any(not math.isfinite(item) or item <= 0 for item in grid):
            errors.append("Frequency grid needs at least two positive finite points")
        elif any(right <= left for left, right in zip(grid, grid[1:])):
            errors.append("Frequency grid must be strictly increasing")
        if not math.isfinite(config.sweep.power_dbm):
            errors.append("Power must be finite")
        if not math.isfinite(config.sweep.ifbw_hz) or config.sweep.ifbw_hz <= 0:
            errors.append("IFBW must be positive")
        if config.sweep.averaging < 1:
            errors.append("Averaging must be at least one")
        if (
            not config.cal_kit.name.strip()
            or not config.cal_kit.version.strip()
            or not config.cal_kit.connector_type.strip()
            or not config.cal_kit.standards
        ):
            errors.append("A versioned calibration-kit definition is required")
        required_standards = STANDARD_SEQUENCE.get(config.method, ())
        missing_standards = [item for item in required_standards if item not in config.cal_kit.standards]
        if missing_standards:
            errors.append(f"Calibration-kit definitions missing: {', '.join(missing_standards)}")
        capabilities = self.adapter.capabilities()
        if config.method not in capabilities.supported_methods:
            errors.append(f"{config.method.value} is not supported by this adapter")
        if config.method is CalibrationMethod.ECAL and not self.ecal_enabled:
            errors.append("E-Cal requires an adapter capability and a vendor-specific protocol")
        if config.correction_mode is CorrectionMode.ANALYZER_RESIDENT and not capabilities.supports_analyzer_resident:
            errors.append("Analyzer-resident correction is not supported")
        if config.correction_mode is CorrectionMode.HOST_SIDE and not capabilities.supports_host_side:
            errors.append("Host-side correction is not supported")
        if errors:
            raise WorkflowValidationError("; ".join(errors))

    def run(
        self,
        config: CalibrationConfig,
        progress: Callable[[str], None] | None = None,
    ) -> CalSet:
        if self.state is WorkflowState.ACQUIRING:
            raise WorkflowError("A calibration acquisition is already active")
        self.current_calset = None
        self.saved_path = None
        self.last_error = ""
        self._abort_requested.clear()
        self.validate(config)
        self.state = WorkflowState.VALIDATED
        snapshot = self.adapter.snapshot_state()
        measurements = []
        audit = [AuditEntry("validated", f"{config.method.value}; simulator adapter")]
        pending_error: BaseException | None = None
        try:
            self.adapter.begin_calibration(config)
            self.state = WorkflowState.ACQUIRING
            audit.append(AuditEntry("acquisition-started", config.correction_mode.value))
            for standard_id in STANDARD_SEQUENCE[config.method]:
                if self._abort_requested.is_set():
                    raise InterruptedError("Calibration aborted by user")
                if progress:
                    progress(standard_id)
                if config.method is CalibrationMethod.ECAL:
                    assert self.adapter.ecal_protocol is not None
                    measurement = self.adapter.ecal_protocol.acquire(config)
                else:
                    measurement = self.adapter.measure_standard(standard_id, config)
                measurements.append(measurement)
            if self._abort_requested.is_set():
                raise InterruptedError("Calibration aborted by user")
            if config.correction_mode is CorrectionMode.ANALYZER_RESIDENT:
                solver_evidence = SolverEvidence(
                    provider="analyzer-managed-simulator",
                    version="simulation-only-1",
                    status="simulated-analyzer-evidence",
                    evidence_reference="No production correction solver was executed",
                )
            elif self.solver is None:
                solver_evidence = SolverEvidence(
                    provider="none",
                    version="not-applicable",
                    status="not-executed",
                    evidence_reference="No production correction solver was supplied",
                )
            else:
                solver_evidence = self.solver.solve(config, tuple(measurements))
            self.current_calset = CalSet(
                name=config.name.strip(),
                version=0,
                family_id=str(uuid4()),
                record_id=str(uuid4()),
                created_at=utc_now(),
                method=config.method,
                correction_mode=config.correction_mode,
                analyzer=self.adapter.identity(),
                sweep=config.sweep,
                cal_kit=config.cal_kit,
                raw_measurements=tuple(measurements),
                solver_evidence=solver_evidence,
                verification_results=(),
                audit_log=tuple(audit + [AuditEntry("acquisition-complete", f"{len(measurements)} raw standards")]),
            )
            self.state = WorkflowState.READY_FOR_VERIFICATION
        except InterruptedError as exc:
            pending_error = exc
            self.adapter.abort()
            self.state = WorkflowState.ABORTED
            self.last_error = str(exc)
        except Exception as exc:
            pending_error = exc
            self.adapter.abort()
            self.state = WorkflowState.FAILED
            self.last_error = str(exc)
        finally:
            try:
                self.adapter.restore_state(snapshot)
            except Exception as restore_error:
                self.state = WorkflowState.FAILED
                self.last_error = f"{self.last_error}; state restore failed: {restore_error}".strip("; ")
                if pending_error is None:
                    pending_error = restore_error
        if pending_error is not None:
            raise WorkflowError(self.last_error) from pending_error
        assert self.current_calset is not None
        return self.current_calset

    def abort(self) -> None:
        self._abort_requested.set()
        if self.state is WorkflowState.ACQUIRING:
            self.adapter.abort()

    def verify(self) -> bool:
        if self.state not in {WorkflowState.READY_FOR_VERIFICATION, WorkflowState.VERIFICATION_FAILED}:
            raise WorkflowError("Verification is only allowed after acquisition")
        assert self.current_calset is not None
        snapshot = self.adapter.snapshot_state()
        verification_error: Exception | None = None
        result = None
        try:
            result = self.adapter.verify(self.current_calset)
        except Exception as exc:
            verification_error = exc
            self.adapter.abort()
        finally:
            try:
                self.adapter.restore_state(snapshot)
            except Exception as restore_error:
                if verification_error is None:
                    verification_error = restore_error
                else:
                    verification_error = WorkflowError(f"{verification_error}; state restore failed: {restore_error}")
        if verification_error is not None:
            self.state = WorkflowState.FAILED
            self.last_error = str(verification_error)
            raise WorkflowError(self.last_error) from verification_error
        assert result is not None
        self.current_calset = replace(
            self.current_calset,
            verification_results=self.current_calset.verification_results + (result,),
            audit_log=self.current_calset.audit_log
            + (AuditEntry("verification", "passed" if result.passed else "failed"),),
        )
        self.state = WorkflowState.VERIFIED if result.passed else WorkflowState.VERIFICATION_FAILED
        return result.passed

    def save_verified(self) -> CalSet:
        if self.state is not WorkflowState.VERIFIED or self.current_calset is None:
            raise WorkflowError("Only a verified CalSet can be saved")
        self.current_calset, self.saved_path = self.library.save_new_version(self.current_calset)
        self.state = WorkflowState.SAVED
        return self.current_calset

    def apply(self) -> None:
        if self.state is not WorkflowState.SAVED or self.current_calset is None:
            raise WorkflowError("A verified, saved CalSet is required before apply")
        if not self.current_calset.verification_passed:
            raise WorkflowError("Verification gate rejected the CalSet")
        if self.current_calset.correction_mode is CorrectionMode.HOST_SIDE:
            evidence = self.current_calset.solver_evidence
            if evidence.error_terms is None or not evidence.independently_validated:
                raise WorkflowError("Host-side apply requires independently validated solver error terms")
        snapshot = self.adapter.snapshot_state()
        try:
            if self.current_calset.correction_mode is CorrectionMode.HOST_SIDE:
                self.adapter.apply_host_side(self.current_calset)
            else:
                self.adapter.apply_analyzer_resident(self.current_calset)
        except Exception as exc:
            self.adapter.abort()
            try:
                self.adapter.restore_state(snapshot)
            except Exception as restore_error:
                exc = WorkflowError(f"{exc}; state restore failed: {restore_error}")
            self.state = WorkflowState.FAILED
            self.last_error = str(exc)
            raise WorkflowError(self.last_error) from exc
        self.current_calset = replace(
            self.current_calset,
            audit_log=self.current_calset.audit_log + (AuditEntry("applied", self.current_calset.correction_mode.value),),
        )
        self.state = WorkflowState.APPLIED
