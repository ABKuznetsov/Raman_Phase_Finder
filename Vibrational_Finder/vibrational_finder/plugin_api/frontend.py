"""Draft host boundary for a replaceable, toolkit-owned Raman frontend."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, fields, replace
from typing import Literal, Protocol, TYPE_CHECKING

if TYPE_CHECKING:
    from vibrational_finder.plugins.loading import PluginLoadEvent

from .background import MethodRef, ParameterSpec, Scalar, SpectrumView
from .artifacts import ScientificArtifact
from .common import ArtifactRef, Parameters, freeze_parameters
from .data import (
    ReferenceCandidate, ReferenceEditSnapshot, ReferenceEditTarget, ReferenceFetchRequest, ReferenceFetchResult,
    ReferenceFormatInfo, ReferenceKey,
    ReferenceSearchRequest, ReferenceSearchResult, ReferenceSourceInfo,
    SourceConnection, SourceSettingsRow,
)
from .plot_legends import PlotLegend
from .plot_bands import BandCardView, BandDetectionPreviewView, BandLabelView, BandPlotView
from .ui import (
    ActionDescriptor, MenuDescriptor, PanelDescriptor, PlotLayerData, ShowPanelTable, UIContext, WorkspaceDescriptor,
)
from .workflow import ArtifactBinding, PipelineMethodInfo, PipelinePort


FRONTEND_SLOT = "ui.frontend"
OPEN_PROJECT = "raman.project.open"
SAVE_PROJECT = "raman.project.save"
SET_PROJECT_NOTE = "raman.project.note"
RENAME_PROJECT_ITEM = "raman.project.rename"
DELETE_PROJECT_ITEM = "raman.project.delete"
IMPORT_SPECTRUM = "raman.spectrum.import"
SELECT_SPECTRUM = "raman.spectrum.select"
SELECT_BAND = "raman.bands.select"
ADD_PLOT_BAND = "raman.bands.plot.add"
MOVE_PLOT_BAND = "raman.bands.plot.move"
DELETE_PLOT_BAND = "raman.bands.plot.delete"
UNDO_IMPORT = "raman.spectrum.undo-import"
DISPLAY_MODE = "raman.plot.display-mode"
DISPLAY_OFFSET = "raman.plot.offset"
NORMALIZE_DISPLAY = "raman.plot.normalize"
MOVE_PLOT_LEGEND = "raman.plot.legend.move"
ONE_SPECTRUM = "One"
ALL_SELECTED = "All selected"
RUN_MATCH = "raman.search.identify"
RUN_GAIN = "raman.search.next-component"
STOP_GAIN = "raman.search.stop-gain"
SET_PHASE_SEARCH_OPTIONS = "raman.search.configure"
CANCEL_PHASE_SEARCH = "raman.search.cancel"
ACCEPT_PHASE = "raman.candidate.accept"
REMOVE_PHASE = "raman.result.remove"
SET_RESULT_VISIBLE = "raman.result.visible"
RESULT_COLOR = "raman.result.color"
CLEAR_RESULTS = "raman.results.clear"
EXPORT_ACCEPTED_REFERENCES = "raman.results.export-references"
DECONVOLVE = "raman.processing.phase-deconvolution"
SET_PHASE_DISPLAY = "raman.processing.phase-display"
REFRESH_METHODS = "raman.processing.methods"
PEAK_SHAPE = "raman.processing.peak-shape"
SAVE_PHASE_OUTPUT = "raman.processing.save-phase-output"
PREVIEW_PROCESSING = "raman.processing.preview"
APPLY_PROCESSING = "raman.processing.apply"
CANCEL_PROCESSING = "raman.processing.cancel"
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
OPEN_REFERENCE_EDIT = "raman.references.edit.open"
UPDATE_REFERENCE = "raman.references.edit.save"
IMPORT_REFERENCE = "raman.references.import"
EXPORT_REFERENCE = "raman.references.export"
EDIT_MEASUREMENT = "raman.measurement.edit"
CAPTURE_SPECTRUM = "raman.results.capture-spectrum"
CAPTURE_BANDS = "raman.results.capture-bands"
CAPTURE_REFERENCES = "raman.results.capture-references"
CAPTURE_PHASES = "raman.results.capture-phases"
SUMMARIZE_SPECTRUM = "raman.results.summarize-spectrum"
LIST_WORKFLOWS = "raman.workflow.list"
OPEN_WORKFLOW = "raman.workflow.open"
RUN_WORKFLOW = "raman.workflow.run"
CANCEL_WORKFLOW = "raman.workflow.cancel"
LIST_ANALYSES = "raman.results.methods"
RUN_ANALYSIS = "raman.results.run-method"
CANCEL_ANALYSIS = "raman.results.cancel-method"
LIST_MATCH_METHODS = "raman.search.match-methods"
RUN_PLUGIN_ACTION = "raman.plugins.invoke"
CANCEL_PLUGIN_ACTION = "raman.plugins.cancel-action"
CLEAR_PLUGIN_LAYERS = "raman.plugins.clear-overlays"
LIST_SOURCE_SETTINGS = "raman.sources.settings"
CONNECT_SOURCE = "raman.sources.connect"
SET_SOURCE_ENABLED = "raman.sources.set-enabled"
DISCONNECT_SOURCE = "raman.sources.disconnect"
MAINTAIN_SOURCE = "raman.sources.maintain"
CANCEL_SOURCE_OPERATION = "raman.sources.cancel"


@dataclass(frozen=True, slots=True)
class PluginActionRoute:
    """Exact release and placement of an action advertised by the host."""

    method: MethodRef
    target: str | None = None
    panel_id: str | None = None
    workspace_id: str | None = None


@dataclass(frozen=True, slots=True)
class PluginActionView:
    route: PluginActionRoute
    descriptor: ActionDescriptor
    enabled: bool


@dataclass(frozen=True, slots=True)
class PluginDisplayEvent:
    """One completed action's display requests, associated with its job."""

    job: ArtifactRef
    panel_ids: tuple[str, ...] = ()
    artifacts: tuple[ArtifactRef, ...] = ()
    tables: tuple[ShowPanelTable, ...] = ()


@dataclass(frozen=True, slots=True)
class MeasurementField:
    key: str
    label: str
    value: str = ""
    multiline: bool = False


@dataclass(frozen=True, slots=True)
class MeasurementView:
    target: ArtifactRef
    name: str
    fields: tuple[MeasurementField, ...]


@dataclass(frozen=True, slots=True)
class RecipeStep:
    id: str
    method: MethodRef
    alternatives: tuple[PipelineMethodInfo, ...] = ()


@dataclass(frozen=True, slots=True)
class WorkflowChoice:
    target: ArtifactRef
    label: str
    inputs: tuple[PipelinePort, ...]
    outputs: tuple[str, ...]
    steps: tuple[RecipeStep, ...] = ()


@dataclass(frozen=True, slots=True)
class AnalysisChoice:
    method: MethodRef
    label: str
    inputs: tuple[PipelinePort, ...]
    parameters: tuple[ParameterSpec, ...]
    named_inputs: bool


@dataclass(frozen=True, slots=True)
class MatchEvidence:
    """Snapshot of the ranking inputs for a row. Positions are in cm⁻¹."""

    entry: str
    score: float
    position: float
    coverage: float
    shift: float
    matched: int
    total: int
    pairs: tuple[tuple[int, float], ...] | None
    unassigned: tuple[float, ...]
    ranker: str = ""
    priority: str = ""
    masked: tuple[tuple[float, float], ...] = ()
    measured: tuple[float, float] | None = None
    terms: tuple[tuple[str, float], ...] = ()
    combination: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class FrontendTableRow:
    """Ordered scalar cells with an optional host-issued selection target."""

    cells: tuple[Scalar | None, ...]
    target: ArtifactRef | None = None
    markers: tuple[float, ...] = ()
    gain_score: float | None = None
    visible: bool | None = None
    evidence: MatchEvidence | None = None
    selection_origin: str = ""


@dataclass(frozen=True, slots=True)
class PhaseSearchOptions:
    band_source: Literal["automatic", "confirmed"] = "automatic"
    peak_priority: Literal["off", "position", "intensity"] = "off"
    match_ranker: str = ""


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
    replaces_trace: bool = False
    annotations: tuple[BandLabelView, ...] = ()


@dataclass(frozen=True, slots=True)
class FrontendJob:
    target: ArtifactRef
    label: str
    status: Literal["queued", "running", "finished", "failed", "cancelled"]
    completed: int | None = None
    total: int | None = None
    message: str = ""
    details: tuple[str, ...] = ()
    plugin_load: PluginLoadEvent | None = None


@dataclass(frozen=True, slots=True)
class FrontendSeries:
    id: str
    name: str
    members: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ProjectTreeItem:
    """One editable tree object. Virtual groups are excluded."""

    target: ArtifactRef
    name: str
    note: str = ""

    @property
    def deletable(self) -> bool:
        return self.target.kind in ("series", "spectrum")


@dataclass(frozen=True, slots=True)
class DisplayTrace:
    """Display intensities after optional normalization, before the vertical offset."""

    id: str
    name: str
    spectrum: SpectrumView
    offset: float = 0.
    reference_layers: tuple[FrontendLayer, ...] = ()


@dataclass(frozen=True, slots=True)
class WorkspaceView:
    series: tuple[FrontendSeries, ...] = ()
    checked: frozenset[str] = frozenset()
    traces: tuple[DisplayTrace, ...] = ()
    mode: str = ONE_SPECTRUM
    normalized: bool = False
    offset: int = 10
    black: bool = False
    aspect: str = "Fit"
    appearance: Parameters = field(default_factory=dict)
    wavelength: tuple[str, float] | None = None
    kind: str = "raman"

    def __post_init__(self) -> None:
        object.__setattr__(self, "appearance", freeze_parameters(self.appearance))

    @property
    def stacked(self) -> bool:
        return self.mode == ALL_SELECTED


@dataclass(frozen=True, slots=True)
class ProcessingField:
    """A scalar control. Choice pairs contain the stored value and translation key."""

    id: str
    label: str
    default: Scalar
    minimum: int | float = 0
    maximum: int | float = 0
    step: int | float = 1
    decimals: int = 0
    choices: tuple[tuple[Scalar, str], ...] = ()
    methods: tuple[str, ...] = ()
    odd: bool = False

    def enabled(self, method: str | None) -> bool:
        return not self.methods or method in self.methods


@dataclass(frozen=True, slots=True)
class ProcessingMethod:
    """An approved method in a particular slot, pinned to its exact release."""

    method: MethodRef
    label: str
    parameters: tuple[ParameterSpec, ...]
    slot: str


@dataclass(frozen=True, slots=True)
class PeakModel:
    id: str
    version: str
    label: str
    available: bool = True


@dataclass(frozen=True, slots=True)
class PhaseToggle:
    field: str
    label: str
    checked: bool


@dataclass(frozen=True, slots=True)
class PhaseRow:
    key: str
    name: str
    color: str
    bands: int
    controls: tuple[PhaseToggle, ...]


@dataclass(frozen=True, slots=True)
class PhaseEditorView:
    models: tuple[PeakModel, ...]
    selected: tuple[str, str]
    traces: tuple[PhaseToggle, ...]
    rows: tuple[PhaseRow, ...]
    fitted: bool = False
    removed: int = 0
    retained: int = 0
    ambiguous: int = 0
    saved_output: bool = False
    models_loaded: bool = False


@dataclass(frozen=True, slots=True)
class ProcessingPanel:
    """Use section=key and the scalar fields for preview. Apply/cancel target the returned preview."""

    key: str
    title_key: str
    hint: str
    initially_expanded: bool = False
    fields: tuple[ProcessingField, ...] = ()
    operation: str = ""
    action: str = PREVIEW_PROCESSING
    action_label: str = "Preview"
    apply_label: str = "Apply preview"
    axis_unit: bool = False
    phase_layers: bool = False
    band_table: bool = False
    method_slot: str = ""
    methods: tuple[ProcessingMethod, ...] = ()
    requires_preview: bool = False
    preview_available: bool = True


@dataclass(frozen=True, slots=True)
class ProcessingPreview:
    target: ArtifactRef
    section: str
    parameters: Parameters
    message: str = ""
    method: MethodRef | None = None
    band_detection: BandDetectionPreviewView | None = None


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
    reference_edit: ReferenceEditSnapshot | None = None
    reference_formats: tuple[ReferenceFormatInfo, ...] = ()
    background_preview: ArtifactRef | None = None
    active_spectrum: ArtifactRef | None = None
    workspace: WorkspaceView | None = None
    map_count: int = 0
    processing_panels: tuple[ProcessingPanel, ...] = ()
    processing_preview: ProcessingPreview | None = None
    phase_editor: PhaseEditorView | None = None
    phase_search_options: PhaseSearchOptions | None = None
    measurement: MeasurementView | None = None
    scientific_results: tuple[ScientificArtifact, ...] = ()
    result_selection: ArtifactRef | None = None
    workflows: tuple[WorkflowChoice, ...] = ()
    workflow_recipe: WorkflowChoice | None = None
    workflow_outputs: tuple[ArtifactBinding, ...] = ()
    analyses: tuple[AnalysisChoice, ...] = ()
    match_methods: tuple[ProcessingMethod, ...] = ()
    plugin_actions: tuple[PluginActionView, ...] = ()
    plugin_display: PluginDisplayEvent | None = None
    plugin_running: PluginActionRoute | None = None
    source_settings: tuple[SourceSettingsRow, ...] = ()
    source_selection: str | None = None
    project_tree: tuple[ProjectTreeItem, ...] = ()
    legends: tuple[PlotLegend, ...] = ()
    band_plot: BandPlotView = field(default_factory=BandPlotView)
    selected_band: ArtifactRef | None = None
    band_card: BandCardView | None = None
    needs_save_on_close: bool = False
    map_series: tuple[tuple[str, str, int, str], ...] = ()


@dataclass(frozen=True, slots=True)
class FrontendPatch:
    """Only changed view fields. A missing base means a complete resynchronization."""

    base_revision: int | None
    revision: int
    changes: tuple[tuple[str, object], ...]

    @classmethod
    def between(cls, previous: FrontendView | None, view: FrontendView) -> FrontendPatch:
        changes = tuple((f.name, getattr(view, f.name)) for f in fields(view)
                        if f.name != "revision" and (previous is None or
                                                    getattr(previous, f.name) != getattr(view, f.name)))
        return cls(previous.revision if previous else None, view.revision, changes)

    def apply(self, view: FrontendView | None) -> FrontendView:
        if self.base_revision is None:
            return FrontendView(revision=self.revision, **dict(self.changes))
        if view is None or view.revision != self.base_revision:
            raise ValueError("Read the updated view and try again.")
        return replace(view, revision=self.revision, **dict(self.changes))

    def affects(self, *names: str) -> bool:
        return self.base_revision is None or any(name in names for name, _ in self.changes)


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
    MAINTAIN_SOURCE with operation="install_zip" takes the RRUFF, ROD, WURM or Oulu CRD source ID,
    a package key and one local ZIP file in selected_paths.
    Use "install_rds" with OpenSpecy, its package key and one local RDS file.
    MAINTAIN_SOURCE with operation="download_collections" takes one or more
    listed built-in source IDs as true flags (rruff, rod), without a single
    reference_source_id. Cancellation applies to the whole selection.
    Spectrum import accepts optional instrument and laser_nm parameters.
    Open project accepts an optional positive integer revision from the file's history.
    Project tree edits take one target from project_tree against the view that
    opened the dialog. Rename accepts name. Delete accepts no parameters.
    Plot appearance takes named scalar properties from the plot appearance
    description. The legacy value parameter still selects a preset aspect.
    Display actions take only value: One or All selected for the mode,
    a boolean for normalization, and a percentage from 0 to 150 for offset.
    Offset zero overlays the selected spectra at their display intensities.
    Move plot legend takes one target from legends and the new x and y
    in plot data coordinates. The anchor is specified by the legend.
    Background preview and undo operate on the active trace. Apply requires
    the preview reference exposed by the current view.
    Processing preview takes section and named scalar fields from processing_panels.
    For a plugin pass processing_method and its own parameters without a section key.
    Apply and cancel take the processing_preview target at the latest view revision.
    Match and Next component search enabled local sources with optional text and element filters.
    Accept/remove take one current row target; deconvolution takes no operands.
    Accepted phase color and visibility take one current accepted row target
    and the color (#RRGGBB) or visible parameter. Clear takes no operands and
    affects the current list. Export accepted references takes the selected
    accepted row targets, a listed export suffix, and one selected path.
    Use a directory for a batch. For a single native card, overwrite is
    an optional boolean for confirmed replacement.
    Peak shape uses id and version. Phase display takes field, visible and optionally phase.
    Measurement edits target the current measurement and take named text fields.
    Capture actions take no targets. Summarize takes a saved spectrum result.
    Workflow open takes one JSON path. Run takes the workflow choice followed by
    saved scientific result references in the order of its named input ports.
    List analyses for one saved result. Run uses analysis_method, its parameter
    fields and saved result references in the order of the declared input ports.
    Plugin Match uses analysis_method from match_methods and an optional fresh
    reference_query, restricted to the local User Library.
    Plugin actions use plugin_action from the current view and its numeric
    parameters. A renderer may add workspace_id when using the panel in one
    of the advertised workspaces that contain it.
    Band Search uses the active trace's confirmed bands and takes no operands.
    Select band takes one measured-band target from a displayed marker or the
    current band table. The view then exposes its details and local samples
    in band_card. Selecting a marker can focus its owning spectrum.
    Add plot band targets band_plot.add_target and takes a position in the
    spectrum's x units. Move plot band takes the same parameter and a marker
    target. Delete plot band takes a marker target and no parameters.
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
    reference_edit_target: ReferenceEditTarget | None = None
    reference_export_key: ReferenceKey | None = None
    processing_method: MethodRef | None = None
    analysis_method: MethodRef | None = None
    workflow_methods: tuple[tuple[str, MethodRef], ...] = ()
    plugin_action: PluginActionRoute | None = None
    source_connection: SourceConnection | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "parameters", freeze_parameters(self.parameters))
        object.__setattr__(self, "targets", tuple(self.targets))
        object.__setattr__(self, "selected_paths", tuple(self.selected_paths))
        object.__setattr__(self, "workflow_methods", tuple(self.workflow_methods))


@dataclass(frozen=True, slots=True)
class FrontendCommandReceipt:
    """Acceptance is not completion; queued work is represented in the view."""

    status: Literal["accepted", "rejected", "stale"]
    job: ArtifactRef | None = None
    message: str = ""


@dataclass(frozen=True, slots=True)
class FrontendCapabilities:
    """Optional facilities used to adapt standard screens before mounting them."""

    canvas: bool = True
    file_picker: bool = True
    text_prompt: bool = True


@dataclass(frozen=True, slots=True)
class MapControl:
    id: str
    kind: Literal["button", "choice", "entry", "label", "status", "canvas"]
    label: str = ""
    when: Literal["ready", "idle", "busy", "always"] = "ready"
    expand: bool = False
    submit: str = ""


@dataclass(frozen=True, slots=True)
class MapScreenSpec:
    rows: tuple[tuple[MapControl, ...], ...]
    title: str = "Raman maps (2D/3D)"
    size: tuple[int, int] = (1040, 620)
    poll_ms: int = 35
    calibration: tuple[tuple[str, str], ...] = (
        ("First channel (cm⁻¹)", "0"), ("Channel step (cm⁻¹)", "1"), ("X step (µm)", ""), ("Y step (µm)", ""),
    )


class MapRenderer(Protocol):
    """Toolkit adapter for a host-owned 2D map editor."""

    def add_row(self, items: tuple[MapControl, ...], invoke: Callable[[str], None]) -> None: ...
    def display(self, item: MapControl, enabled: bool, value: str | tuple[list[str], int] | None) -> None: ...
    def value(self, key: str) -> str | int: ...
    def choose_file(self, title: str) -> str | None: ...
    def calibrate(self, shape: tuple[int, int, int]) -> tuple[tuple[str, ...], str | None] | None: ...
    def prompt(self, title: str, prompt: str, text: str) -> str | None: ...
    def finish(self, added: bool | None) -> None: ...


class MapCanvas(Protocol):
    def image(self, x: int, y: int, w: int, h: int, rgb: bytes) -> None: ...
    def text(self, x: float, y: float, label: str, anchor: str = "center") -> None: ...
    def line(self, points: list[tuple[float, float]], color: str, width: float) -> None: ...
    def box(self, x: float, y: float, right: float, bottom: float, color: str, width: float) -> None: ...


class MapBinding(Protocol):
    @property
    def spec(self) -> MapScreenSpec: ...
    def mount(self) -> None: ...
    def tick(self) -> None: ...
    def draw(self, canvas: MapCanvas, width: int, height: int) -> None: ...
    def press(self, x: int, y: int) -> None: ...
    def move(self, x: int, y: int) -> None: ...
    def release(self, x: int, y: int) -> None: ...


class MapEditor(Protocol):
    def bind(self, renderer: MapRenderer, capabilities: FrontendCapabilities = FrontendCapabilities()) -> MapBinding: ...
    def close(self) -> None: ...


class FrontendHost(Protocol):
    """Session-scoped port; no application, project or widget objects cross it."""

    def describe_interface(self, capabilities: FrontendCapabilities = FrontendCapabilities()):
        """Shared desktop spec. Bind commands by id, never by label."""
        ...

    def begin_map_workspace(self, revision: int) -> MapEditor:
        """Create an isolated editor for the current view with checked publication."""
        ...

    def read_view(self, after_revision: int | None = None) -> FrontendView | None:
        """Return the latest view, or None if unchanged; do not wait."""
        ...

    def read_patch(self, after_revision: int | None = None) -> FrontendPatch | None:
        """Poll changed fields, or return a full patch when the base has expired."""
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
