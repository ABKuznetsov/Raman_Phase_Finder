"""Typed boundaries for spectrum processing and peak profiles."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from .background import BaselineEstimate, SpectrumView
from .common import BandView, ComputeContext, Parameters, freeze_parameters


SMOOTHING_SLOT = "processing.smoothing"
TRANSFORM_SLOT = "processing.transform"
BAND_DETECTION_SLOT = "processing.band_detection"
PEAK_SHAPE_SLOT = "processing.peak_shape"


@dataclass(frozen=True, slots=True)
class BaselineRequest:
    spectrum: SpectrumView
    parameters: Parameters

    def __post_init__(self) -> None:
        object.__setattr__(self, "parameters", freeze_parameters(self.parameters))


class BaselineProvider(Protocol):
    """Estimate a baseline on the input grid; the host performs the subtraction."""

    def __call__(self, request: BaselineRequest, context: ComputeContext) -> BaselineEstimate: ...


@dataclass(frozen=True, slots=True)
class SmoothingRequest:
    spectrum: SpectrumView
    parameters: Parameters

    def __post_init__(self) -> None:
        object.__setattr__(self, "parameters", freeze_parameters(self.parameters))


@dataclass(frozen=True, slots=True)
class SmoothingResult:
    """Smoothed ordinates in original sample order and intensity units."""

    y: tuple[float, ...]
    warnings: tuple[str, ...] = ()


class SmoothingProvider(Protocol):
    def __call__(self, request: SmoothingRequest, context: ComputeContext) -> SmoothingResult: ...


@dataclass(frozen=True, slots=True)
class TransformRequest:
    """One detached input spectrum and the selected method parameters."""

    spectrum: SpectrumView
    parameters: Parameters

    def __post_init__(self) -> None:
        object.__setattr__(self, "parameters", freeze_parameters(self.parameters))


@dataclass(frozen=True, slots=True)
class TransformResult:
    """A complete spectrum with its own grid and explicit output units.

    Transforms may change the grid or units. The host checks the spectrum and
    provenance before exposing the result as a workflow artifact.
    """

    spectrum: SpectrumView
    effective_parameters: Parameters = field(default_factory=dict)
    warnings: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "effective_parameters", freeze_parameters(self.effective_parameters))


class TransformProvider(Protocol):
    def __call__(self, request: TransformRequest, context: ComputeContext) -> TransformResult: ...


@dataclass(frozen=True, slots=True)
class BandDetectionRequest:
    spectrum: SpectrumView
    parameters: Parameters

    def __post_init__(self) -> None:
        object.__setattr__(self, "parameters", freeze_parameters(self.parameters))


@dataclass(frozen=True, slots=True)
class BandDetectionResult:
    """Measured bands in input units, not candidate reference bands."""

    bands: tuple[BandView, ...]
    warnings: tuple[str, ...] = ()


class BandDetectionProvider(Protocol):
    def __call__(self, request: BandDetectionRequest, context: ComputeContext) -> BandDetectionResult: ...


@dataclass(frozen=True, slots=True)
class PeakShapeRequest:
    """Evaluate one peak at each x; center and positive FWHM use x_unit."""

    x: tuple[float, ...]
    x_unit: str
    center: float
    fwhm: float
    parameters: Parameters

    def __post_init__(self) -> None:
        object.__setattr__(self, "parameters", freeze_parameters(self.parameters))


@dataclass(frozen=True, slots=True)
class PeakShapeResult:
    """Finite, nonnegative, unit-height profile; the fitter sets amplitude."""

    y: tuple[float, ...]


class PeakShapeProvider(Protocol):
    def __call__(self, request: PeakShapeRequest, context: ComputeContext) -> PeakShapeResult: ...
