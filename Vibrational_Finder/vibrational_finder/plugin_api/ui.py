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
class ActionDescriptor:
    """A command described by a stable, plugin-qualified ID, not its label."""

    id: str
    label: str
    availability: ActionAvailability = ActionAvailability()
    parameters: tuple[ParameterSpec, ...] = ()
    description: str = ""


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
    target_id: Literal["sidebar.processing"] | None = None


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


ActionIntent: TypeAlias = OpenPanel | ShowArtifact | ShowPlotLayer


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
