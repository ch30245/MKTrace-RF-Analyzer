"""Simulator-first calibration workflow for MKTrace.

The package deliberately contains no VISA, SCPI, or hardware transport.  Real
analyzer integrations must implement :class:`NetworkAnalyzerAdapter` in a
separately reviewed driver.
"""

from .adapter import (
    AnalyzerCapabilities,
    ECalProtocol,
    FakeECalProtocol,
    FakeNetworkAnalyzerAdapter,
    NetworkAnalyzerAdapter,
)
from .solver import CorrectionSolver
from .models import (
    AnalyzerIdentity,
    CalibrationConfig,
    CalibrationKitDefinition,
    CalibrationMethod,
    CalSet,
    CorrectionMode,
    SweepSettings,
    WorkflowState,
)
from .storage import CalSetLibrary
from .workflow import CalibrationWorkflow, WorkflowError, WorkflowValidationError

__all__ = [
    "AnalyzerCapabilities",
    "AnalyzerIdentity",
    "CalibrationConfig",
    "CalibrationKitDefinition",
    "CalibrationMethod",
    "CalibrationWorkflow",
    "CalSet",
    "CalSetLibrary",
    "CorrectionMode",
    "CorrectionSolver",
    "ECalProtocol",
    "FakeECalProtocol",
    "FakeNetworkAnalyzerAdapter",
    "NetworkAnalyzerAdapter",
    "SweepSettings",
    "WorkflowError",
    "WorkflowState",
    "WorkflowValidationError",
]
