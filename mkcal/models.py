from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class CalibrationMethod(str, Enum):
    ECAL = "E-Cal"
    SOLT_UNKNOWN_THRU = "SOLT / Unknown Thru"
    TRL = "TRL"
    LRM = "LRM"
    LRRM = "LRRM"
    MULTILINE_TRL = "Multiline TRL"


class CorrectionMode(str, Enum):
    ANALYZER_RESIDENT = "analyzer-resident"
    HOST_SIDE = "host-side"


class WorkflowState(str, Enum):
    IDLE = "idle"
    VALIDATED = "validated"
    ACQUIRING = "acquiring"
    READY_FOR_VERIFICATION = "ready-for-verification"
    VERIFICATION_FAILED = "verification-failed"
    VERIFIED = "verified"
    SAVED = "saved"
    APPLIED = "applied"
    ABORTED = "aborted"
    FAILED = "failed"


@dataclass(frozen=True)
class AnalyzerIdentity:
    manufacturer: str
    model: str
    serial: str
    firmware: str

    def to_dict(self) -> dict[str, str]:
        return {
            "manufacturer": self.manufacturer,
            "model": self.model,
            "serial": self.serial,
            "firmware": self.firmware,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "AnalyzerIdentity":
        return cls(**{key: str(value[key]) for key in ("manufacturer", "model", "serial", "firmware")})


@dataclass(frozen=True)
class SweepSettings:
    ports: tuple[int, ...]
    frequency_grid_hz: tuple[float, ...]
    power_dbm: float
    ifbw_hz: float
    averaging: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "ports": list(self.ports),
            "frequency_grid_hz": list(self.frequency_grid_hz),
            "power_dbm": self.power_dbm,
            "ifbw_hz": self.ifbw_hz,
            "averaging": self.averaging,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "SweepSettings":
        return cls(
            ports=tuple(int(item) for item in value["ports"]),
            frequency_grid_hz=tuple(float(item) for item in value["frequency_grid_hz"]),
            power_dbm=float(value["power_dbm"]),
            ifbw_hz=float(value["ifbw_hz"]),
            averaging=int(value["averaging"]),
        )


@dataclass(frozen=True)
class CalibrationKitDefinition:
    name: str
    version: str
    connector_type: str
    standards: dict[str, str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "connector_type": self.connector_type,
            "standards": dict(self.standards),
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "CalibrationKitDefinition":
        return cls(
            name=str(value["name"]),
            version=str(value["version"]),
            connector_type=str(value["connector_type"]),
            standards={str(key): str(item) for key, item in dict(value["standards"]).items()},
        )


@dataclass(frozen=True)
class CalibrationConfig:
    name: str
    method: CalibrationMethod
    correction_mode: CorrectionMode
    sweep: SweepSettings
    cal_kit: CalibrationKitDefinition


@dataclass(frozen=True)
class RawStandardMeasurement:
    standard_id: str
    ports: tuple[int, ...]
    frequency_grid_hz: tuple[float, ...]
    samples_ri: tuple[tuple[float, float], ...]
    evidence_kind: str = "simulated-raw-standard"
    acquired_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "standard_id": self.standard_id,
            "ports": list(self.ports),
            "frequency_grid_hz": list(self.frequency_grid_hz),
            "samples_ri": [list(item) for item in self.samples_ri],
            "evidence_kind": self.evidence_kind,
            "acquired_at": self.acquired_at,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "RawStandardMeasurement":
        return cls(
            standard_id=str(value["standard_id"]),
            ports=tuple(int(item) for item in value["ports"]),
            frequency_grid_hz=tuple(float(item) for item in value["frequency_grid_hz"]),
            samples_ri=tuple((float(item[0]), float(item[1])) for item in value["samples_ri"]),
            evidence_kind=str(value["evidence_kind"]),
            acquired_at=str(value["acquired_at"]),
        )


@dataclass(frozen=True)
class SolverEvidence:
    provider: str
    version: str
    status: str
    evidence_reference: str
    error_terms: dict[str, Any] | None = None
    independently_validated: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "version": self.version,
            "status": self.status,
            "evidence_reference": self.evidence_reference,
            "error_terms": self.error_terms,
            "independently_validated": self.independently_validated,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "SolverEvidence":
        return cls(
            provider=str(value["provider"]),
            version=str(value["version"]),
            status=str(value["status"]),
            evidence_reference=str(value["evidence_reference"]),
            error_terms=value.get("error_terms"),
            independently_validated=bool(value.get("independently_validated", False)),
        )


@dataclass(frozen=True)
class VerificationResult:
    passed: bool
    metrics: dict[str, float]
    limits: dict[str, float]
    evidence_reference: str
    performed_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "metrics": dict(self.metrics),
            "limits": dict(self.limits),
            "evidence_reference": self.evidence_reference,
            "performed_at": self.performed_at,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "VerificationResult":
        return cls(
            passed=bool(value["passed"]),
            metrics={str(key): float(item) for key, item in dict(value["metrics"]).items()},
            limits={str(key): float(item) for key, item in dict(value["limits"]).items()},
            evidence_reference=str(value["evidence_reference"]),
            performed_at=str(value["performed_at"]),
        )


@dataclass(frozen=True)
class AuditEntry:
    action: str
    details: str
    occurred_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, str]:
        return {"action": self.action, "details": self.details, "occurred_at": self.occurred_at}

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "AuditEntry":
        return cls(action=str(value["action"]), details=str(value["details"]), occurred_at=str(value["occurred_at"]))


@dataclass(frozen=True)
class CalSet:
    name: str
    version: int
    family_id: str
    record_id: str
    created_at: str
    method: CalibrationMethod
    correction_mode: CorrectionMode
    analyzer: AnalyzerIdentity
    sweep: SweepSettings
    cal_kit: CalibrationKitDefinition
    raw_measurements: tuple[RawStandardMeasurement, ...]
    solver_evidence: SolverEvidence
    verification_results: tuple[VerificationResult, ...]
    audit_log: tuple[AuditEntry, ...]

    @property
    def verification_passed(self) -> bool:
        return bool(self.verification_results and self.verification_results[-1].passed)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "name": self.name,
            "version": self.version,
            "family_id": self.family_id,
            "record_id": self.record_id,
            "created_at": self.created_at,
            "method": self.method.value,
            "correction_mode": self.correction_mode.value,
            "analyzer": self.analyzer.to_dict(),
            "sweep": self.sweep.to_dict(),
            "cal_kit": self.cal_kit.to_dict(),
            "raw_measurements": [item.to_dict() for item in self.raw_measurements],
            "solver_evidence": self.solver_evidence.to_dict(),
            "verification_results": [item.to_dict() for item in self.verification_results],
            "audit_log": [item.to_dict() for item in self.audit_log],
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "CalSet":
        if int(value.get("schema_version", 0)) != 1:
            raise ValueError("Unsupported CalSet schema")
        return cls(
            name=str(value["name"]),
            version=int(value["version"]),
            family_id=str(value["family_id"]),
            record_id=str(value["record_id"]),
            created_at=str(value["created_at"]),
            method=CalibrationMethod(value["method"]),
            correction_mode=CorrectionMode(value["correction_mode"]),
            analyzer=AnalyzerIdentity.from_dict(value["analyzer"]),
            sweep=SweepSettings.from_dict(value["sweep"]),
            cal_kit=CalibrationKitDefinition.from_dict(value["cal_kit"]),
            raw_measurements=tuple(RawStandardMeasurement.from_dict(item) for item in value["raw_measurements"]),
            solver_evidence=SolverEvidence.from_dict(value["solver_evidence"]),
            verification_results=tuple(VerificationResult.from_dict(item) for item in value["verification_results"]),
            audit_log=tuple(AuditEntry.from_dict(item) for item in value["audit_log"]),
        )
