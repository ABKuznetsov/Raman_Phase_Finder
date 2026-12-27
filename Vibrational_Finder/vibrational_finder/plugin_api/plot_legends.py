"""Detached legend entries and their anchors in plot data coordinates."""

from dataclasses import dataclass

from .common import ArtifactRef


@dataclass(frozen=True, slots=True)
class LegendSample:
    kind: str
    text: str = ""


@dataclass(frozen=True, slots=True)
class PhaseLegendEntry:
    key: str
    name: str
    color: str
    samples: tuple[LegendSample, ...] = ()


@dataclass(frozen=True, slots=True)
class PlotLegend:
    target: ArtifactRef
    phases: tuple[PhaseLegendEntry, ...]
    position: tuple[float, float] | None = None
    spectrum_id: str | None = None
    title: str = ""
    color: str = "#c5c5c5"

    symbols: tuple[tuple[str, str], ...] = ()

    @property
    def anchor(self) -> tuple[float, float]:
        """Left/top for shared boxes, right/centre for spectrum boxes."""
        return (0., 0.) if self.spectrum_id is None else (1., .5)
