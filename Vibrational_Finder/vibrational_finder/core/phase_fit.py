"""Persisted phase-subtraction results, independent of the fit implementation."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from .models import SpectralBand


GAUSSIAN_ID = "raman.gaussian"
GAUSSIAN_VERSION = "1.0.0"


@dataclass(frozen=True, slots=True)
class FittedBand:
    position: float
    phase_key: str | None
    mode: str
    assignment: str
    ambiguous: bool
    removed: bool
    baseline: float
    curve_x: tuple[float, ...]
    curve_y: tuple[float, ...]
    fit_parameters: tuple[tuple[str, float], ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "fit_parameters", tuple((str(k), float(v)) for k, v in self.fit_parameters))


@dataclass(frozen=True, slots=True)
class PhaseSubtractionFit:
    """Computed fit arrays or the corresponding sequences from a project archive."""

    x: Sequence[float]
    measured: Sequence[float]
    corrected: Sequence[float]
    bands: tuple[FittedBand, ...]
    background: Sequence[float]
    peak_shape_id: str = GAUSSIAN_ID
    peak_shape_version: str = GAUSSIAN_VERSION


@dataclass(frozen=True, slots=True)
class PhaseFitResult:
    references: dict[str, tuple[SpectralBand, ...]]
    fit: PhaseSubtractionFit | None
