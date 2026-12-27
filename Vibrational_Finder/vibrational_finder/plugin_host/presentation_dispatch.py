"""Resolve declarative presentation contributions without a GUI toolkit."""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

from vibrational_finder.plugin_api.project_storage import PROJECT_SCOPES
from vibrational_finder.cancellation import JobCancelled, checkpoint
from vibrational_finder.core.app_paths import app_data_root
from vibrational_finder.plugin_api.background import MethodRef, ParameterSpec, normalize_parameters
from vibrational_finder.plugin_api.data_access import DataAccess
from vibrational_finder.plugin_api.runtime import RUNTIME_INVOKE, InvocationContinuation, InvocationResult, RuntimeInvoke
from vibrational_finder.plugin_api.ui import (
    UI_ACTION_SLOT, UI_MENU_SLOT, UI_PANEL_SLOT, UI_PLOT_LAYER_SLOT, UI_WORKSPACE_SLOT,
    ActionAvailability, ActionBinding, ActionDescriptor, ActionRequest, ActionResult, ColorRGB, MenuDescriptor, OpenPanel,
    PanelDescriptor, PlotCurve, PlotLabel, PlotLayerData, PlotLayerDescriptor, PlotMarker, ShowArtifact, ShowPlotLayer,
    UIContext, WorkspaceDescriptor, WorkspaceView, FileParameter, ChoiceParameter, TextParameter, ShowPanelTable, PlotRowPoint,
)
from vibrational_finder.plugin_host.compute_context import HostComputeContext
from vibrational_finder.plugins import PluginRegistry, RegisteredContribution, get_registry
from vibrational_finder.plugins.installed_loader import require_active_contribution
from vibrational_finder.plugins.package_store import PluginStore
from vibrational_finder.plugins.permissions import (
    ARTIFACT_PAYLOAD_READ_SCOPES, ARTIFACT_REFERENCES_READ, PLACEMENT_PERMISSIONS,
    SELECTED_BANDS_READ, SELECTED_SPECTRUM_READ, PHASE_FIT_READ,
    UI_ACTION_INVOKE, UI_PLOT_LAYER_ADD, UI_WORKSPACE_ADD, PermissionStore,
)


_TYPES = {
    UI_ACTION_SLOT: ActionBinding, UI_MENU_SLOT: MenuDescriptor, UI_PANEL_SLOT: PanelDescriptor,
    UI_PLOT_LAYER_SLOT: PlotLayerDescriptor, UI_WORKSPACE_SLOT: WorkspaceDescriptor,
}


@dataclass(frozen=True, slots=True)
class PresentationAction:
    method: MethodRef
    descriptor: ActionDescriptor


@dataclass(frozen=True, slots=True)
class PresentationAuthorization:
    method: MethodRef
    entry: RegisteredContribution
    grants: frozenset[tuple[str, str]] | None
    target: str | None = None
    panel_id: str | None = None
    workspace_id: str | None = None

    def allows(self, scope: str) -> bool:
        if scope in (RUNTIME_INVOKE, *ARTIFACT_PAYLOAD_READ_SCOPES, *PROJECT_SCOPES) and (
            self.entry.release is None or self.grants is None
        ):
            return False
        return self.grants is None or (
            scope in self.entry.requested_access and (self.method.contribution_id, scope) in self.grants
        )

    def data_read_scopes(self) -> frozenset[str]:
        if not self.allows(ARTIFACT_REFERENCES_READ):
            return frozenset()
        return frozenset(scope for scope in ARTIFACT_PAYLOAD_READ_SCOPES if self.allows(scope))


def _method(entry: RegisteredContribution) -> MethodRef:
    return MethodRef(entry.plugin_id, entry.contribution.id, entry.plugin_version,
                     entry.release.digest if entry.release is not None else None)


def _text(value: object, max_len: int = 512) -> None:
    if not isinstance(value, str) or len(value) > max_len or "\0" in value:
        raise ValueError("Invalid presentation label.")


def _color(value: ColorRGB | None) -> None:
    if value is not None and (not isinstance(value, ColorRGB) or any(
        type(part) is not int or not 0 <= part <= 255 for part in (value.red, value.green, value.blue)
    )):
        raise ValueError("Invalid plot color.")


def _coordinate(value: float) -> None:
    if type(value) not in (int, float) or not isfinite(value):
        raise ValueError("Plot coordinates must be finite.")


def _check_table_link(table, intents):
    if not isinstance(table.reference_json, str):
        raise ValueError("Invalid reference card.")
    if table.reference_json:
        from vibrational_finder.services.reference_card_io import decode_reference_json
        card = decode_reference_json(table.reference_json.encode("utf-8"), strict=True)
        if card.get("version") != 2 or not table.rows:
            raise ValueError("A result table requires a complete Raman reference v2.")
    if (not isinstance(table.low_area_rows, tuple) or len(table.low_area_rows) > len(table.rows)
            or any(type(i) is not int or not 0 <= i < len(table.rows) for i in table.low_area_rows)
            or len(set(table.low_area_rows)) != len(table.low_area_rows)):
        raise ValueError("Invalid low-area row indices.")
    if not isinstance(table.plot_layer_id, str) or not isinstance(table.plot_points, tuple):
        raise ValueError("Invalid table link.")
    if not table.plot_layer_id and not table.plot_points:
        return
    # A row may target only the plugin's own layer returned by this invocation.
    matches = [it.data for it in intents if isinstance(it, ShowPlotLayer) and it.layer_id == table.plot_layer_id]
    if (len(matches) != 1 or not isinstance(matches[0], PlotLayerData)
            or not isinstance(matches[0].labels, tuple) or not table.plot_points
            or len(table.plot_points) != len(table.rows)):
        raise ValueError("Table links require one point per row and a matching plot layer.")
    for point in table.plot_points:
        if not isinstance(point, PlotRowPoint):
            raise ValueError("Invalid plot row point.")
        _coordinate(point.x)
        if point.y is not None:
            _coordinate(point.y)
        if point.label_index is not None and (type(point.label_index) is not int
                or not 0 <= point.label_index < len(matches[0].labels)):
            raise ValueError("Unknown plot label.")


def _check_layer(data: PlotLayerData, context: UIContext) -> None:
    spectrum = context.spectrum
    units = ("cm-1", "a.u.") if spectrum is None else (spectrum.x_unit, spectrum.y_unit)
    if (not isinstance(data, PlotLayerData) or data.standalone is not (spectrum is None)
            or (data.x_unit, data.y_unit) != units):
        raise ValueError("A plugin plot layer must use the active spectrum's units.")
    if any(not isinstance(items, tuple) or not all(isinstance(item, cls) for item in items)
           for items, cls in ((data.curves, PlotCurve), (data.markers, PlotMarker), (data.labels, PlotLabel))):
        raise ValueError("Plot layers require immutable tuples of curves, markers and labels.")
    if any(not isinstance(curve.points, tuple) for curve in data.curves):
        raise ValueError("Plot curves require immutable points.")
    if (len(data.curves) > 24 or sum(len(curve.points) for curve in data.curves) > 100_000
            or len(data.markers) > 1000 or len(data.labels) > 256):
        raise ValueError("The plugin plot layer exceeds the display limits.")
    for curve in data.curves:
        _text(curve.label)
        _color(curve.color)
        for point in curve.points:
            if not isinstance(point, tuple) or len(point) != 2:
                raise ValueError("Plot curves require coordinate pairs.")
            _coordinate(point[0])
            _coordinate(point[1])
    for marker in data.markers:
        _text(marker.label)
        _color(marker.color)
        _coordinate(marker.x)
        if marker.y is not None:
            _coordinate(marker.y)
    for label in data.labels:
        _text(label.text)
        if type(label.mode) is not bool:
            raise ValueError("Invalid mode label.")
        _text(label.assignment, 256)
        _text(label.assignment_ru, 256)
        _color(label.color)
        _coordinate(label.x)
        _coordinate(label.y)


class PresentationDispatcher:
    """Project approved contributions and return validated intents, never native widgets."""

    def __init__(
        self, *, registry: PluginRegistry | None = None, store: PluginStore | None = None,
        host_views: frozenset[str] = frozenset(),
    ) -> None:
        self.registry = get_registry() if registry is None else registry
        self.store = PluginStore(app_data_root() / "plugins") if store is None else store
        self.permissions = PermissionStore(self.store.root)
        self.host_views = host_views

    def _active(self, entry: RegisteredContribution, scope: str):
        require_active_contribution(entry, self.registry, self.store)
        if entry.release is not None and (
            scope not in entry.requested_access
            or not self.permissions.allowed_for(entry.release, entry.contribution.id, scope)
        ):
            raise ValueError("This presentation contribution does not have the requested permission.")
        item = entry.contribution
        implementation = item.implementation
        if not isinstance(implementation, _TYPES[item.slot]):
            raise ValueError("The registered presentation contribution has the wrong type.")
        descriptor = implementation.descriptor if isinstance(implementation, ActionBinding) else implementation
        if isinstance(implementation, ActionBinding) and (
            not isinstance(descriptor, ActionDescriptor) or not isinstance(descriptor.availability, ActionAvailability)
            or not callable(getattr(implementation.handler, "invoke", None))
        ):
            raise ValueError("Invalid presentation action descriptor or handler.")
        if isinstance(implementation, ActionBinding) and (
            not isinstance(descriptor.parameters, tuple) or len(descriptor.parameters) > 16
            or any(not isinstance(field, (ParameterSpec, ChoiceParameter, FileParameter, TextParameter)) or not isinstance(field.id, str)
                   for field in descriptor.parameters)
            or len({field.id for field in descriptor.parameters}) != len(descriptor.parameters)
            or not isinstance(descriptor.advanced_parameters, tuple)
            or len(descriptor.advanced_parameters) > len(descriptor.parameters)
            or any(not isinstance(key, str) or key not in {f.id for f in descriptor.parameters}
                   for key in descriptor.advanced_parameters)
        ):
            raise ValueError("Invalid presentation action parameters.")
        if isinstance(implementation, ActionBinding):
            for field in descriptor.parameters:
                _text(field.label)
            kinds = descriptor.availability.required_artifact_kinds
            if not isinstance(kinds, tuple) or any(not isinstance(kind, str) for kind in kinds):
                raise ValueError("Invalid presentation action requirements.")
        if descriptor.id != item.id:
            raise ValueError("A presentation descriptor must use its contribution ID.")
        return implementation

    def _owned(self, owner: RegisteredContribution, slot: str, id: str, scope: str):
        if not isinstance(id, str) or not id:
            raise ValueError("Expected a declared presentation contribution ID.")
        try:
            entry = self.registry.resolve(slot, id)
        except KeyError as exc:
            raise ValueError("A referenced presentation contribution is not installed.") from exc
        if (entry.plugin_id, entry.plugin_version, entry.release) != (
            owner.plugin_id, owner.plugin_version, owner.release,
        ):
            raise ValueError("A presentation contribution cannot take ownership of another plugin's UI.")
        return self._active(entry, scope)

    def _placed(
        self, slot: str, placement_scope: str, *, target: str | None = None,
    ) -> tuple[tuple[RegisteredContribution, MenuDescriptor | PanelDescriptor], ...]:
        result = []
        for entry in self.registry.contributions(slot):
            try:
                declaration = self._active(entry, placement_scope)
                if target is not None and declaration.target_id != target:
                    continue
                if not isinstance(declaration.action_ids, tuple) or len(declaration.action_ids) > 64:
                    continue
            except (OSError, ValueError, RecursionError):
                continue
            result.append((entry, declaration))
        return tuple(result)

    def placed_actions(self, target: str) -> tuple[PresentationAction, ...]:
        if target not in PLACEMENT_PERMISSIONS:
            raise ValueError("Unknown placement target.")
        scope = PLACEMENT_PERMISSIONS[target]
        slot = UI_PANEL_SLOT if target == "sidebar.processing" else UI_MENU_SLOT
        declarations = self._placed(slot, scope, target=target)
        actions = {}
        for entry, declaration in declarations:
            for id in declaration.action_ids:
                try:
                    binding = self._owned(entry, UI_ACTION_SLOT, id, UI_ACTION_INVOKE)
                    action = self.registry.resolve(UI_ACTION_SLOT, id)
                    _text(binding.descriptor.label)
                    actions[_method(action)] = PresentationAction(_method(action), binding.descriptor)
                except (OSError, ValueError, KeyError, RecursionError):
                    continue
        return tuple(actions.values())

    def panels(self, *, target: str | None = None) -> tuple[PanelDescriptor, ...]:
        """List approved panels, optionally restricted to an explicit shortcut target."""
        panels = []
        for _, declaration in self._placed(UI_PANEL_SLOT, "ui.panel.add", target=target):
            try:
                _text(declaration.title)
            except ValueError:
                continue
            panels.append(declaration)
        return tuple(panels)

    def panel(self, panel_id: str) -> PanelDescriptor:
        try:
            return self._active(self.registry.resolve(UI_PANEL_SLOT, panel_id), "ui.panel.add")
        except KeyError as exc:
            raise ValueError("The selected plugin panel is not available.") from exc

    def panel_actions(self, panel_id: str) -> tuple[PresentationAction, ...]:
        panel = self.panel(panel_id)
        owner = self.registry.resolve(UI_PANEL_SLOT, panel_id)
        actions = {}
        for identifier in panel.action_ids if isinstance(panel.action_ids, tuple) and len(panel.action_ids) <= 64 else ():
            try:
                action = self._owned(owner, UI_ACTION_SLOT, identifier, UI_ACTION_INVOKE)
                _text(action.descriptor.label)
                method = _method(self.registry.resolve(UI_ACTION_SLOT, identifier))
                actions[method] = PresentationAction(method, action.descriptor)
            except (OSError, ValueError, KeyError, RecursionError):
                continue
        return tuple(actions.values())

    def plot_layers(self) -> tuple[PlotLayerDescriptor, ...]:
        layers = []
        for entry in self.registry.contributions(UI_PLOT_LAYER_SLOT):
            try:
                descriptor = self._active(entry, UI_PLOT_LAYER_ADD)
                _text(descriptor.label)
            except (OSError, ValueError, RecursionError):
                continue
            layers.append(descriptor)
        return tuple(layers)

    def workspaces(self) -> tuple[WorkspaceDescriptor, ...]:
        results = []
        for entry in self.registry.contributions(UI_WORKSPACE_SLOT):
            try:
                descriptor = self._active(entry, UI_WORKSPACE_ADD)
                _text(descriptor.title)
                if not isinstance(descriptor.views, tuple) or len(descriptor.views) > 16:
                    continue
                for view in descriptor.views:
                    if not isinstance(view, WorkspaceView) or view.region not in ("main", "sidebar", "bottom"):
                        raise ValueError("Unknown workspace region.")
                    if view.kind == "panel":
                        self._owned(entry, UI_PANEL_SLOT, view.view_id, "ui.panel.add")
                    elif (view.kind != "host_view" or not isinstance(view.view_id, str)
                          or view.view_id not in self.host_views):
                        raise ValueError("This workspace refers to an unavailable view.")
            except (OSError, ValueError, RecursionError):
                continue
            results.append(descriptor)
        return tuple(results)

    def authorize(
        self, method: MethodRef, *, target: str | None = None, panel_id: str | None = None,
        workspace_id: str | None = None,
    ) -> PresentationAuthorization:
        try:
            entry = self.registry.resolve(UI_ACTION_SLOT, method.contribution_id)
        except KeyError as exc:
            raise ValueError("The requested action is not installed.") from exc
        if _method(entry) != method:
            raise ValueError("This exact action release is no longer active.")
        self._active(entry, UI_ACTION_INVOKE)
        if target is not None and not any(action.method == method for action in self.placed_actions(target)):
            raise ValueError("This action is no longer available at the selected placement.")
        if panel_id is not None and not any(action.method == method for action in self.panel_actions(panel_id)):
            raise ValueError("This action is no longer available in the selected panel.")
        if workspace_id is not None and not any(
            view.id == workspace_id and any(item.kind == "panel" and item.view_id == panel_id for item in view.views)
            for view in self.workspaces()
        ):
            raise ValueError("This action's workspace is no longer available.")
        grants = self.permissions.allowed_contributions(entry.release) if entry.release is not None else None
        return PresentationAuthorization(method, entry, grants, target, panel_id, workspace_id)

    def require_current(self, authorization: PresentationAuthorization) -> None:
        current = self.authorize(authorization.method, target=authorization.target, panel_id=authorization.panel_id,
                                 workspace_id=authorization.workspace_id)
        if current.entry is not authorization.entry or current.grants != authorization.grants:
            raise ValueError("The plugin action or its permissions changed while it was running.")

    @staticmethod
    def scoped_context(authorization: PresentationAuthorization, context: UIContext) -> UIContext:
        return UIContext(
            has_project=context.has_project,
            spectrum=context.spectrum if authorization.allows(SELECTED_SPECTRUM_READ) else None,
            spectrum_id=context.spectrum_id if authorization.allows(SELECTED_SPECTRUM_READ) else "",
            spectrum_name=context.spectrum_name if authorization.allows(SELECTED_SPECTRUM_READ) else "",
            phase_bands=context.phase_bands if authorization.allows(PHASE_FIT_READ) else (),
            bands=tuple(context.bands) if context.bands is not None and authorization.allows(SELECTED_BANDS_READ) else None,
            artifacts=tuple(context.artifacts) if authorization.allows(ARTIFACT_REFERENCES_READ) else (),
        )

    @staticmethod
    def require_context(authorization: PresentationAuthorization, require: ActionAvailability, context: UIContext) -> UIContext:
        scoped = PresentationDispatcher.scoped_context(authorization, context)
        if ((require.requires_project and not scoped.has_project)
                or (require.requires_spectrum and scoped.spectrum is None)
                or (require.requires_bands and not scoped.bands)
                or not set(require.required_artifact_kinds) <= {ref.kind for ref in scoped.artifacts}):
            raise ValueError("The selected context or data permission does not satisfy this action.")
        return scoped

    def invoke(
        self, method: MethodRef, request: ActionRequest, *, target: str | None = None,
        compute: HostComputeContext | None = None,
    ) -> ActionResult:
        return self.invoke_authorized(self.authorize(method, target=target), request, compute=compute)

    def invoke_authorized(
        self, authorization: PresentationAuthorization, request: ActionRequest,
        *, compute: HostComputeContext | None = None, runtime: RuntimeInvoke | None = None,
        continuation: InvocationResult | None = None, on_result: InvocationContinuation | None = None,
        data: DataAccess | None = None,
        storage=None,
    ) -> ActionResult:
        checkpoint()
        self.require_current(authorization)
        if on_result is not None and (continuation is None or not callable(on_result)):
            raise ValueError("A completion subscriber requires a finished invocation.")
        entry = authorization.entry
        binding = self._active(entry, UI_ACTION_INVOKE)
        if data is not None and not authorization.data_read_scopes():
            raise ValueError("This action lacks permission to read saved artifact payloads.")
        resume = None
        if runtime is not None or continuation is not None:
            if not (authorization.allows(RUNTIME_INVOKE) and authorization.allows(ARTIFACT_REFERENCES_READ)):
                raise ValueError("This action lacks permission to invoke methods on artifact references.")
            resume = getattr(binding.handler, "resume", None)
            if not callable(resume):
                raise ValueError("An action using runtime invocation must implement resume.")
        context = request.context
        scoped = self.require_context(authorization, binding.descriptor.availability, context)
        if storage is not None and not any(authorization.allows(s) for s in PROJECT_SCOPES):
            raise PermissionError("Plugin project storage access denied.")
        arguments = ActionRequest(
            scoped, normalize_parameters(binding.descriptor.parameters, request.parameters), runtime=runtime, data=data, storage=storage,
        )
        compute = HostComputeContext() if compute is None else compute
        try:
            if compute.is_cancelled():
                raise JobCancelled()
            if continuation is not None and resume is not None:
                result = (resume if on_result is None else on_result)(arguments, continuation, compute)
            else:
                result = binding.handler.invoke(arguments, compute)
        except JobCancelled:
            raise
        except (Exception, SystemExit) as exc:
            raise ValueError(f"{binding.descriptor.label} could not complete its action.") from exc
        checkpoint()
        if compute.is_cancelled():
            raise JobCancelled()
        self.validate_result(authorization, result, context)
        return result

    def validate_result(
        self, authorization: PresentationAuthorization, result: ActionResult, context: UIContext,
    ) -> None:
        """Check again immediately before displaying a queued result on the owner thread."""
        self.require_current(authorization)
        if (not isinstance(result, ActionResult) or not isinstance(result.intents, tuple)
                or not isinstance(result.notices, tuple) or len(result.intents) > 16 or len(result.notices) > 16):
            raise ValueError("Invalid presentation response.")
        entry = authorization.entry
        for notice in result.notices:
            _text(notice)
        for intent in result.intents:
            if isinstance(intent, OpenPanel):
                self._owned(entry, UI_PANEL_SLOT, intent.panel_id, "ui.panel.add")
            elif isinstance(intent, ShowPanelTable):
                if intent.panel_id != authorization.panel_id:
                    raise ValueError("The table must belong to the invoking panel.")
                self._owned(entry, UI_PANEL_SLOT, intent.panel_id, "ui.panel.add")
                _text(intent.caption)
                _text(intent.caption_ru)
                if (not isinstance(intent.columns, tuple) or not 1 <= len(intent.columns) <= 8
                        or not isinstance(intent.rows, tuple) or len(intent.rows) > 2000
                        or not isinstance(intent.rows_ru, tuple) or len(intent.rows_ru) not in (0, len(intent.rows))
                        or any(not isinstance(row, tuple) or len(row) != len(intent.columns)
                               for row in (*intent.rows, *intent.rows_ru))
                        or any(not isinstance(c, str) or len(c) > 128 or (c and not c.isprintable())
                               for row in (intent.columns, *intent.rows, *intent.rows_ru) for c in row)):
                    raise ValueError("Invalid plugin table.")
                for details in (intent.details, intent.details_ru):
                    if not isinstance(details, tuple) or len(details) not in (0, len(intent.rows)):
                        raise ValueError("Invalid plugin row details.")
                    for detail in details:
                        _text(detail)
                _check_table_link(intent, result.intents)
            elif isinstance(intent, ShowArtifact):
                if not authorization.allows(ARTIFACT_REFERENCES_READ) or intent.artifact not in context.artifacts:
                    raise ValueError("The action cannot display an unavailable artifact.")
            elif isinstance(intent, ShowPlotLayer):
                self._owned(entry, UI_PLOT_LAYER_SLOT, intent.layer_id, UI_PLOT_LAYER_ADD)
                _check_layer(intent.data, context)
            else:
                raise ValueError("Unknown presentation intent.")

    def require_layer(self, authorization: PresentationAuthorization, layer_id: str) -> None:
        self.require_current(authorization)
        self._owned(authorization.entry, UI_PLOT_LAYER_SLOT, layer_id, UI_PLOT_LAYER_ADD)
