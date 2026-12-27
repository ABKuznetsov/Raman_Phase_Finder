"""Declarative UI contributions and scoped action requests for SDK v1.

Descriptors identify contributions; they do not activate them or grant access.
The host resolves IDs, checks context and permissions, and validates all
returned data before presentation. It binds results to the action's exact
release and originating selection, discarding stale responses. No contracts
here expose native UI or a live project, and none of the intents edit project data.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Protocol, TypeAlias

from .background import ParameterSpec, SpectrumView
from .common import ArtifactRef, BandView, ComputeContext, Parameters, freeze_parameters
from .data_access import DataAccess
from .project_storage import ProjectStorage
from .runtime import InvocationResult, RuntimeInvoke


UI_PANEL_SLOT = "ui.panel"
UI_ACTION_SLOT = "ui.action"
UI_MENU_SLOT = "ui.menu"
UI_PLOT_LAYER_SLOT = "ui.plot_layer"
UI_WORKSPACE_SLOT = "ui.workspace"


@dataclass(frozen=True, slots=True)
class ActionAvailability:
    """All specified requirements must hold in the host's current selection."""

    requires_project: bool = False
    requires_spectrum: bool = False
    requires_bands: bool = False
    required_artifact_kinds: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class HelpTopic:
    """Local plain text for one command, panel or workspace. No handlers or URLs are opened."""

    what: str
    why: str
    how: str
    title: str = ""

    def __post_init__(self):
        for value in (self.what, self.why, self.how):
            if not isinstance(value, str) or not value.strip() or len(value) > 1600 or "\0" in value:
                raise ValueError("Help sections need 1–1600 characters of plain text.")
        if not isinstance(self.title, str) or len(self.title) > 120 or "\0" in self.title:
            raise ValueError("Invalid help title.")


@dataclass(frozen=True, slots=True)
class TextParameter:
    """Short single-line input for named results and structured lists."""
    id: str
    label: str
    default: str = ""
    kind: Literal["text"] = field(default="text", init=False)

    def __post_init__(self):
        if not self.id or not self.label:
            raise ValueError("Invalid text parameter.")
        self.normalize(self.default)

    def normalize(self, value):
        if not isinstance(value, str) or len(value)>256 or not value.isprintable():
            raise ValueError(self.label)
        return value.strip()


@dataclass(frozen=True, slots=True)
class ChoiceParameter:
    id: str
    label: str
    choices: tuple[str, ...]
    default: str
    kind: Literal["choice"] = field(default="choice", init=False)

    def __post_init__(self):
        if (not self.id or not self.label or not isinstance(self.choices, tuple) or not 1 <= len(self.choices) <= 128
                or any(not isinstance(s, str) or not s.isprintable() or not 1 <= len(s) <= 120 for s in self.choices)
                or self.default not in self.choices or len(set(self.choices)) != len(self.choices)):
            raise ValueError("Invalid choice parameter.")

    def normalize(self, value):
        if not isinstance(value, str) or value not in self.choices:
            raise ValueError(f"{self.label} — select a listed value.")
        return value


@dataclass(frozen=True, slots=True)
class FileParameter:
    """The host lets the user pick a file. No path is supplied by the plugin."""

    id: str
    label: str
    extensions: tuple[str, ...]
    default: str = field(default="", init=False)
    kind: Literal["file"] = field(default="file", init=False)

    def __post_init__(self):
        if (not self.id or not self.label or not isinstance(self.extensions, tuple) or not 1 <= len(self.extensions) <= 32
                or any(not isinstance(s, str) or not s.isascii() or not s.isalnum() or len(s) > 16 for s in self.extensions)):
            raise ValueError("Invalid file parameter.")

    @property
    def pattern(self):
        return " ".join("*." + s for s in self.extensions)

    def normalize(self, value):
        if (not isinstance(value, str) or not value.isprintable() or len(value) > 4096
                or not value.lower().endswith(tuple("." + s.lower() for s in self.extensions))):
            raise ValueError(self.label)
        return value


@dataclass(frozen=True, slots=True)
class ActionDescriptor:
    """A command described by a stable, plugin-qualified ID, not its label."""

    id: str
    label: str
    availability: ActionAvailability = ActionAvailability()
    parameters: tuple[ParameterSpec | ChoiceParameter | FileParameter | TextParameter, ...] = ()
    description: str = ""
    help_en: HelpTopic | None = None
    help_ru: HelpTopic | None = None
    advanced_parameters: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PanelResultView:
    """Display an artifact using one of the host's supported renderers."""

    artifact_kind: str
    renderer: Literal["summary", "table", "plot"]
    title: str


@dataclass(frozen=True, slots=True)
class PanelDescriptor:
    """A panel for OpenPanel or a workspace. A sidebar shortcut is opt-in."""

    id: str
    title: str
    action_ids: tuple[str, ...] = ()
    result_views: tuple[PanelResultView, ...] = ()
    description: str = ""
    target_id: Literal["sidebar.processing", "sidebar.tab"] | None = None
    help_en: HelpTopic | None = None
    help_ru: HelpTopic | None = None


@dataclass(frozen=True, slots=True)
class MenuDescriptor:
    """Place registered commands in a host-defined menu target, in order."""

    id: str
    target_id: str
    action_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PlotLayerDescriptor:
    """An owned display layer. Registration or redraw never runs a handler."""

    id: str
    label: str
    description: str = ""


@dataclass(frozen=True, slots=True)
class WorkspaceView:
    """Place a registered panel or a host-provided view in a supported region."""

    region: Literal["main", "sidebar", "bottom"]
    kind: Literal["panel", "host_view"]
    view_id: str


@dataclass(frozen=True, slots=True)
class WorkspaceDescriptor:
    """Host-arranged views; the host controls layout and view lifecycle."""

    id: str
    title: str
    views: tuple[WorkspaceView, ...]
    help_en: HelpTopic | None = None
    help_ru: HelpTopic | None = None


@dataclass(frozen=True, slots=True)
class PhaseBandView:
    position: float
    phase_id: str
    name: str
    ambiguous: bool


@dataclass(frozen=True, slots=True)
class UIContext:
    """Host-selected snapshots only. Missing bands differ from an empty list.

    Bands, when supplied, belong to the selected spectrum and use its units.
    Artifact references identify available items, not handles used to open them.
    """

    has_project: bool
    spectrum: SpectrumView | None = None
    bands: tuple[BandView, ...] | None = None
    artifacts: tuple[ArtifactRef, ...] = ()
    spectrum_id: str = ""
    spectrum_name: str = ""
    phase_bands: tuple[PhaseBandView, ...] = ()


@dataclass(frozen=True, slots=True)
class ActionRequest:
    """Active context, validated parameters and optional host capabilities."""

    context: UIContext
    parameters: Parameters = field(default_factory=dict)
    runtime: RuntimeInvoke | None = None
    data: DataAccess | None = None
    storage: ProjectStorage | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "parameters", freeze_parameters(self.parameters))


@dataclass(frozen=True, slots=True)
class ColorRGB:
    """An optional sRGB display hint, with each channel in 0..255."""

    red: int
    green: int
    blue: int


PlotPoint: TypeAlias = tuple[float, float]


@dataclass(frozen=True, slots=True)
class PlotCurve:
    points: tuple[PlotPoint, ...]
    label: str = ""
    color: ColorRGB | None = None


@dataclass(frozen=True, slots=True)
class PlotMarker:
    """An XY marker, or an X-position marker when y is omitted."""

    x: float
    y: float | None = None
    label: str = ""
    color: ColorRGB | None = None


@dataclass(frozen=True, slots=True)
class PlotLabel:
    x: float
    y: float
    text: str
    color: ColorRGB | None = None
    mode: bool = False
    assignment: str = ""
    assignment_ru: str = ""


@dataclass(frozen=True, slots=True)
class PlotLayerData:
    """Coordinates use the explicit units below, not pixels or axis fractions.

    The host checks finiteness, size limits and axis compatibility, treats text
    as plain text, and owns theme, visibility, redraw and export behavior.
    """

    x_unit: str
    y_unit: str
    curves: tuple[PlotCurve, ...] = ()
    markers: tuple[PlotMarker, ...] = ()
    labels: tuple[PlotLabel, ...] = ()
    standalone: bool = False  # Explicit opt-in for a blank Raman plot.


@dataclass(frozen=True, slots=True)
class OpenPanel:
    panel_id: str


@dataclass(frozen=True, slots=True)
class ShowArtifact:
    """Display one of the artifacts exposed in the action's request."""

    artifact: ArtifactRef


@dataclass(frozen=True, slots=True)
class ShowPlotLayer:
    """Present validated data in an action owner's registered layer."""

    layer_id: str
    data: PlotLayerData


@dataclass(frozen=True, slots=True)
class PlotRowPoint:
    """Unrounded point on the matching layer. Omit y for a vertical line."""

    x: float
    y: float | None = None
    label_index: int | None = None


@dataclass(frozen=True, slots=True)
class ShowPanelTable:
    """Plain data for the originating panel, validated by the host."""

    panel_id: str
    caption: str
    columns: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    caption_ru: str = ""
    rows_ru: tuple[tuple[str, ...], ...] = ()
    details: tuple[str, ...] = ()
    details_ru: tuple[str, ...] = ()
    plot_layer_id: str = ""
    plot_points: tuple[PlotRowPoint, ...] = ()
    low_area_rows: tuple[int, ...] = ()
    # Optional complete reference. Only the host can prompt for a file or open
    # the library editor. Returning a card never saves or changes anything.
    reference_json: str = ""


ActionIntent: TypeAlias = OpenPanel | ShowArtifact | ShowPlotLayer | ShowPanelTable


@dataclass(frozen=True, slots=True)
class ActionResult:
    """Presentation proposals for the host to accept or reject as a group."""

    intents: tuple[ActionIntent, ...] = ()
    notices: tuple[str, ...] = ()


class ActionHandler(Protocol):
    """Bound by the host to an ActionDescriptor for explicit invocation only."""

    def invoke(self, request: ActionRequest, context: ComputeContext) -> ActionResult: ...


class ResumableActionHandler(ActionHandler, Protocol):
    """Optionally receive the host-validated output of a scheduled method."""

    def resume(
        self, request: ActionRequest, result: InvocationResult, context: ComputeContext,
    ) -> ActionResult: ...


@dataclass(frozen=True, slots=True)
class ActionBinding:
    """Implementation of a ui.action contribution in an ordinary Python package."""

    descriptor: ActionDescriptor
    handler: ActionHandler
