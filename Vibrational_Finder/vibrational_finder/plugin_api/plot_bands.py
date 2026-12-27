"""Detached measured-band targets, plot annotations and peak details."""

from dataclasses import dataclass

from .background import SpectrumView
from .common import ArtifactRef, BandView


BAND_PREVIEW_LAYER = "raman.bands.preview"


@dataclass(frozen=True, slots=True)
class BandMarkerView:
    target: ArtifactRef
    spectrum_id: str
    x: float
    y: float
    selected: bool = False


@dataclass(frozen=True, slots=True)
class BandLabelView:
    x: float
    y: float
    text: str
    color: str
    kind: str
    anchor_y: float
    selected: bool = False
    key: str = ""
    strength: float = 0.
    details: str = ""
    mode: str = ""
    symmetry: str = ""
    assignment: str = ""


@dataclass(frozen=True, slots=True)
class BandPlotView:
    markers: tuple[BandMarkerView, ...] = ()
    labels: tuple[BandLabelView, ...] = ()
    add_target: ArtifactRef | None = None
    preview: bool = False


@dataclass(frozen=True, slots=True)
class BandDetectionPreviewView:
    """Proposed peaks on the active spectrum before the user applies them."""

    spectrum: ArtifactRef
    bands: tuple[BandView, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class BandCardView:
    """Peak parameters and up to five samples from the owning spectrum."""

    target: ArtifactRef
    position: float
    x_unit: str
    width: float
    prominence: float
    mode: str
    symmetry: str
    assignment: str
    confidence: float
    local_intensity: float | None = None
    residual: float | None = None
    profile: SpectrumView | None = None
