from __future__ import annotations

from abc import ABC, abstractmethod

from .models import CalibrationConfig, RawStandardMeasurement, SolverEvidence


class CorrectionSolver(ABC):
    """Host-side solver boundary; no concrete solver ships in this phase.

    A future implementation must return traceable evidence and must not mark it
    independently validated until a separate review and golden-vector campaign
    has established that claim.
    """

    @abstractmethod
    def solve(
        self,
        config: CalibrationConfig,
        raw_measurements: tuple[RawStandardMeasurement, ...],
    ) -> SolverEvidence:
        raise NotImplementedError
