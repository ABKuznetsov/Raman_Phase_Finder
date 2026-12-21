"""Standard workspace regions, tabs, and result table columns."""

from dataclasses import dataclass

from .language import Labelled
from types import MappingProxyType


@dataclass(frozen=True, slots=True)
class SplitSpec:
    pane_ids: tuple[str, ...]
    stretch: tuple[int, ...]
    initial_sizes: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class TabSpec(Labelled):
    id: str
    label_key: str


@dataclass(frozen=True, slots=True)
class ColumnSpec(Labelled):
    label_key: str
    tooltip: str


@dataclass(frozen=True, slots=True)
class TableSpec(Labelled):
    id: str
    label_key: str
    columns: tuple[ColumnSpec, ...]


MAIN_SPLIT = SplitSpec(("project", "spectra", "analysis"), (0, 1, 1), (190, 920, 390))
CENTER_SPLIT = SplitSpec(("plot", "candidates"), (3, 2), (520, 260))
RIGHT_TABS = (
    TabSpec("elements", "Elements"),
    TabSpec("processing", "Processing"),
    TabSpec("details", "Compound details"),
)
CANDIDATES = TableSpec("candidates", "Candidate list", (
    ColumnSpec("Source", "Reference library or source"),
    ColumnSpec("Formula", "Chemical formula"),
    ColumnSpec("Compound", "Compound name or database entry"),
    ColumnSpec("Laser (nm)", "Raman excitation wavelength in nm. Click the arrow to filter the results."),
    ColumnSpec("Match", "Combined match score (0–100)"),
    ColumnSpec("Gain", "Remaining unassigned bands explained after accepting a component. "
               "Automatic Raman: matched / remaining bands. Sorted by positional quality and coverage of both spectra. "
               "Not a phase fraction."),
))
ACCEPTED = TableSpec("accepted", "Accepted results", (
    ColumnSpec("Color", "Plot color. Double-click or use the context menu to change it."),
    ColumnSpec("Compound", "Accepted compound name"),
    ColumnSpec("Match", "Combined match score"),
))
SELECTED_REFERENCES_LABEL = "Selected references"
ELEMENT_FILTERS_LABEL = "Element filters"
SEARCH_QUERY_PLACEHOLDER = "Name, mineral or formula"
CLEAR_SEARCH_LABEL = "Clear search"
COMPOSITION_SEARCH_LABELS = MappingProxyType({
    "search": "Search database",
    "auto": "Identify compounds",
    "bands": "Band search",
})
