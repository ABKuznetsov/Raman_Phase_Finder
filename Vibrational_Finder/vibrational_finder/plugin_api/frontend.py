"""Draft host boundary for a replaceable, toolkit-owned Raman frontend."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Protocol

from .background import Scalar, SpectrumView
from .common import ArtifactRef, Parameters, freeze_parameters
from .data import (
    ReferenceCandidate, ReferenceFetchRequest, ReferenceFetchResult, ReferenceFormatInfo, ReferenceKey,
    ReferenceSearchRequest, ReferenceSearchResult, ReferenceSourceInfo,
)
from .ui import (
    ActionDescriptor, MenuDescriptor, PanelDescriptor, PlotLayerData, UIContext, WorkspaceDescriptor,
)


FRONTEND_SLOT = "ui.frontend"
OPEN_PROJECT = "raman.project.open"
SAVE_PROJECT = "raman.project.save"
IMPORT_SPECTRUM = "raman.spectrum.import"
SELECT_SPECTRUM = "raman.spectrum.select"
UNDO_IMPORT = "raman.spectrum.undo-import"
RUN_MATCH = "raman.search.identify"
RUN_GAIN = "raman.search.next-component"
ACCEPT_PHASE = "raman.candidate.accept"
REMOVE_PHASE = "raman.result.remove"
DECONVOLVE = "raman.processing.phase-deconvolution"
RUN_BAND_SEARCH = "raman.bands.search.run"
BAND_SEARCH_RESULTS = "raman.band-search.candidates"
BACKGROUND_PREVIEW = "raman.background.preview"
BACKGROUND_APPLY = "raman.background.apply"
BACKGROUND_UNDO = "raman.background.undo"
LIST_REFERENCE_SOURCES = "raman.references.sources"
SEARCH_REFERENCES = "raman.references.search"
FETCH_REFERENCE = "raman.references.fetch"
LIST_REFERENCE_FORMATS = "raman.references.formats"
CREATE_REFERENCE = "raman.references.create"
IMPORT_REFERENCE = "raman.references.import"
EXPORT_REFERENCE = "raman.references.export"


@dataclass(frozen=True, slots=True)
class FrontendTableRow:
    """Ordered scalar cells with an optional host-issued selection target."""

    cells: tuple[Scalar | None, ...]
    target: ArtifactRef | None = None
    markers: tuple[float, ...] = ()


@dataclass(frozen=True, slots=True)
class FrontendTable:
    id: str
    title: str
    columns: tuple[str, ...]
    rows: tuple[FrontendTableRow, ...]


@dataclass(frozen=True, slots=True)
class FrontendLayer:
    id: str
    data: PlotLayerData


@dataclass(frozen=True, slots=True)
class FrontendJob:
    target: ArtifactRef
    label: str
    status: Literal["queued", "running", "finished", "failed", "cancelled"]
    completed: int | None = None
    total: int | None = None
    message: str = ""


@dataclass(frozen=True, slots=True)
class FrontendSeries:
    id: str
    name: str
    members: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DisplayTrace:
    id: str
    name: str
    spectrum: SpectrumView
    offset: float = 0.


@dataclass(frozen=True, slots=True)
class WorkspaceView:
    series: tuple[FrontendSeries, ...] = ()
    checked: frozenset[str] = frozenset()
    traces: tuple[DisplayTrace, ...] = ()
    mode: str = "One"
    normalized: bool = False
    offset: int = 10
    black: bool = False
    aspect: str = "Fit"


@dataclass(frozen=True, slots=True)
class FrontendView:
    """Detached presentation snapshot with a session-local monotonic revision."""

    revision: int
    context: UIContext
    project_title: str | None = None
    project_modified: bool = False
    actions: tuple[ActionDescriptor, ...] = ()
    menus: tuple[MenuDescriptor, ...] = ()
    panels: tuple[PanelDescriptor, ...] = ()
    workspaces: tuple[WorkspaceDescriptor, ...] = ()
    tables: tuple[FrontendTable, ...] = ()
    layers: tuple[FrontendLayer, ...] = ()
    jobs: tuple[FrontendJob, ...] = ()
    project_has_path: bool = False
    reference_sources: tuple[ReferenceSourceInfo, ...] = ()
    reference_search: ReferenceSearchResult | None = None
    reference_card: ReferenceFetchResult | None = None
    reference_saved: ReferenceCandidate | None = None
    reference_formats: tuple[ReferenceFormatInfo, ...] = ()
    background_preview: ArtifactRef | None = None
    active_spectrum: ArtifactRef | None = None
    workspace: WorkspaceView | None = None


@dataclass(frozen=True, slots=True)
class FrontendCommand:
    """Request a host action against the snapshot that the user acted on.

    Targets refer to objects exposed by that snapshot. Paths are explicit
    user selections for actions that accept them, not permission to access
    the filesystem. The host checks both before acting. Reference read
    actions do not take paths. Create takes a native JSON document as
    immutable text; import and export take one explicitly selected path.
    Fetch only accepts a candidate from the current search result. Export
    also accepts the last card created or imported by this session.
    Custom formats are selected by suffix from the current format listing.
    Spectrum import accepts optional instrument and laser_nm parameters.
    Background preview and undo operate on the active trace. Apply requires
    the preview reference exposed by the current view.
    Match and Next component search enabled local sources with optional text and element filters.
    Accept/remove take one current row target; deconvolution takes no operands.
    Band Search uses the active trace's confirmed bands and takes no operands.
    """

    action_id: str
    view_revision: int
    parameters: Parameters = field(default_factory=dict)
    targets: tuple[ArtifactRef, ...] = ()
    selected_paths: tuple[str, ...] = ()
    reference_source_id: str | None = None
    reference_query: ReferenceSearchRequest | None = None
    reference_fetch: ReferenceFetchRequest | None = None
    reference_json: str | None = None
    reference_export_key: ReferenceKey | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "parameters", freeze_parameters(self.parameters))
        object.__setattr__(self, "targets", tuple(self.targets))
        object.__setattr__(self, "selected_paths", tuple(self.selected_paths))


@dataclass(frozen=True, slots=True)
class FrontendCommandReceipt:
    """Acceptance is not completion; queued work is represented in the view."""

    status: Literal["accepted", "rejected", "stale"]
    job: ArtifactRef | None = None
    message: str = ""


class FrontendHost(Protocol):
    """Session-scoped port; no application, project or widget objects cross it."""

    def describe_interface(self):
        """Shared desktop spec. Bind commands by id, never by label."""
        ...

    def read_view(self, after_revision: int | None = None) -> FrontendView | None:
        """Return the latest view, or None if unchanged; do not wait."""
        ...

    def submit(self, command: FrontendCommand) -> FrontendCommandReceipt:
        """Check action, permissions and revision; queue lengthy work in the host."""
        ...

    def mark_ready(self) -> None:
        """Report that the chosen frontend can render and handle user input."""
        ...


class FrontendProvider(Protocol):
    """One trusted, explicitly selected frontend per desktop process.

    Selection precedes import of any candidate's toolkit. The selected
    frontend runs on the main thread and owns its event loop and windows.
    It releases its resources on exit; the host retains project state,
    handles unsaved changes and interprets the returned exit status.
    """

    def run(self, host: FrontendHost) -> int: ...
