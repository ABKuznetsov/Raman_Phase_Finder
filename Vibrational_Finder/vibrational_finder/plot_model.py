"""Backend-neutral description of a spectrum plot's drawable data.

Coordinates may be borrowed read-only sequences or numerical arrays. The model
does not convert large traces to Python objects or contain any canvas objects.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import KW_ONLY, dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Literal

from vibrational_finder.core.models import SpectralBand
from vibrational_finder.layers.bands import reference_peak_label
from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.plugin_api.plot_legends import LegendSample


class CanvasLayer(StrEnum):
    BACKGROUND = "background"
    GRID = "grid"
    AXES = "axes"
    OBSERVED = "observed"
    PROCESSED = "processed"
    REFERENCE_PROFILE = "reference_profile"
    REFERENCE_BANDS = "reference_bands"
    REFERENCE_TICKS = "reference_ticks"
    OBSERVED_BANDS = "observed_bands"
    ASSIGNED_BANDS = "assigned_bands"
    UNASSIGNED_BANDS = "unassigned_bands"
    PEAK_LABELS = "peak_labels"
    MODE_LABELS = "mode_labels"
    ASSIGNMENT_LABELS = "assignment_labels"
    PLUGIN_OVERLAY = "plugin_overlay"
    CURSOR = "cursor"
    LEGEND = "legend"


@dataclass(frozen=True, slots=True)
class CanvasItemTag:
    layer: CanvasLayer
    owner_id: str | None = None
    object_id: str | None = None
    exportable: bool = True


@dataclass(frozen=True, slots=True)
class PlotPen:
    color: str
    width: float
    style: Literal["solid", "dash", "dot"] = "solid"


@dataclass(frozen=True, slots=True)
class PlotCurve:
    x: Sequence[float]
    y: Sequence[float]
    tag: CanvasItemTag
    pen: PlotPen
    _: KW_ONLY
    name: str | None = None
    data_item: bool = False
    connect: Literal["pairs"] | None = None
    ignore_bounds: bool = False
    z: int | None = None


@dataclass(frozen=True, slots=True)
class PlotMarkers:
    x: Sequence[float]
    y: Sequence[float]
    tag: CanvasItemTag
    pen: PlotPen
    _: KW_ONLY
    symbol: Literal["o", "x", "tick"] = "o"
    size: int = 8
    brush: str | None = None
    use_cache: bool | None = None
    hoverable: bool = False
    band_target: ArtifactRef | None = None
    selected: bool = False
    ignore_bounds: bool = False
    z: int | None = None


@dataclass(frozen=True, slots=True)
class PlotLabel:
    x: float
    y: float
    text: str
    color: str
    anchor_y: float
    tag: CanvasItemTag
    selected: bool = False
    key: str = ""
    strength: float = 0.
    details: str = ""
    mode: str = ""
    symmetry: str = ""
    assignment: str = ""


PlotItem = PlotCurve | PlotMarkers | PlotLabel


@dataclass(frozen=True, slots=True)
class PlotContent:
    items: tuple[PlotItem, ...] = ()
    legend_samples: Mapping[str, tuple[LegendSample, ...]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "legend_samples", MappingProxyType(dict(self.legend_samples)))


@dataclass(frozen=True, slots=True)
class AxisLabel:
    text: str
    units: str


@dataclass(frozen=True, slots=True)
class ObservedPlot:
    spectrum_id: str
    title: str
    x_axis: AxisLabel
    y_axis: AxisLabel
    x_limits: tuple[float, float] | None
    content: PlotContent


def build_band_annotations(
    band: SpectralBand, x: float, y: float, color: str, owner_id: str, object_id: str, *,
    mode: bool = False, assignment: bool = False, position: bool = False, below: bool = False,
    exportable: bool = True, label_key: str = "", phase_name: str = "",
) -> tuple[tuple[PlotLabel, ...], tuple[LegendSample, ...]]:
    mode_text = getattr(band, "mode", "") or ""
    symmetry = getattr(band, "symmetry", "") or ""
    details = " · ".join(dict.fromkeys(str(t) for t in
                          (phase_name, f"{band.position:.1f}", mode_text, symmetry, getattr(band, "assignment", "")) if t))
    key = f"{label_key or (owner_id + '/' + object_id)}/{band.position:.12g}"
    entries = (
        (CanvasLayer.PEAK_LABELS, "position", f"{band.position:.1f}" if position else ""),
        (CanvasLayer.MODE_LABELS, "mode", reference_peak_label(band) if mode else ""),
        (CanvasLayer.ASSIGNMENT_LABELS, "assignment",
         reference_peak_label(band, show_mode=False, show_assignment=True) if assignment else ""),
    )
    labels = []
    samples = []
    for layer, kind, text in entries:
        if not text:
            continue
        row = len(labels)
        anchor_y = -0.2 - row if below else 1.2 + row
        tag = CanvasItemTag(layer, owner_id, f"{object_id}-{layer.value}", exportable)
        labels.append(PlotLabel(float(x), float(y), text, color, anchor_y, tag, key=key,
                                strength=abs(float(band.intensity or 0)), details=details,
                                mode=mode_text, symmetry=symmetry, assignment=getattr(band, "assignment", "") or ""))
        samples.append(LegendSample(kind, text))
    return tuple(labels), tuple(samples)


def record_legend_samples(samples_by_phase: dict[str, dict[str, LegendSample]], key: str, *entries: LegendSample) -> None:
    if entries:
        samples = samples_by_phase.setdefault(key, {})
        for entry in entries:
            samples.setdefault(entry.kind, entry)


def ordered_legend_samples(samples_by_phase: Mapping[str, Mapping[str, LegendSample]]) -> dict[str, tuple[LegendSample, ...]]:
    order = ("line", "dash", "dot", "tick", "marker", "mode", "assignment", "position")
    return {key: tuple(samples[kind] for kind in order if kind in samples)
            for key, samples in samples_by_phase.items()}
