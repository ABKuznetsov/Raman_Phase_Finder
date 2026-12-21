"""Use the existing desktop, task lane and plot for declarative UI plugins."""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass, field
from functools import partial

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QHBoxLayout, QInputDialog, QPushButton, QScrollArea, QVBoxLayout, QWidget

from vibrational_finder.interface_model.language import tr
from vibrational_finder.cancellation import JobCancelled
from vibrational_finder.models import ObservedSpectrum
from vibrational_finder.plugin_api.background import Scalar, SpectrumView
from vibrational_finder.plugin_api.common import ArtifactRef, BandView
from vibrational_finder.plugin_api.runtime import RUNTIME_INVOKE, InvocationContinuation, InvocationResult
from vibrational_finder.plugin_api.ui import (
    ActionRequest, ActionResult, OpenPanel, PanelResultView, ShowArtifact, ShowPlotLayer, UIContext,
)
from vibrational_finder.plugin_host.analysis_dispatch import AnalysisDispatcher
from vibrational_finder.plugin_host.data_access import DataAccessSession
from vibrational_finder.plugin_host.presentation_dispatch import (
    PresentationAction, PresentationAuthorization, PresentationDispatcher,
)
from vibrational_finder.plugin_host.runtime_invoke import InvocationSession, PendingInvocation
from vibrational_finder.plugin_host.scientific_executor import ScientificStepExecutor
from vibrational_finder.plugins.permissions import (
    ARTIFACT_REFERENCES_READ, SELECTED_BANDS_READ, SELECTED_SPECTRUM_READ,
)
from vibrational_finder.ui.analysis_job_controller import AnalysisJobController
from vibrational_finder.ui.plugin_panel_view import PluginPanelView, ask_action_parameters


_HOST_VIEWS = frozenset({"scientific-results", "processing"})
_MAX_TRACE_POINTS = 500_000
_MAX_BANDS = 2000
_MAX_PLUGIN_LAYERS = 16


@dataclass(frozen=True, slots=True)
class _ActionRun:
    authorization: PresentationAuthorization
    request: ActionRequest
    generation: object = field(repr=False)
    revision: int
    spectrum: ObservedSpectrum | None = field(repr=False, compare=False)
    runtime: InvocationSession | None = field(default=None, repr=False, compare=False)
    data_access: DataAccessSession | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class _ActionStage:
    run: _ActionRun
    invocation: PendingInvocation | None = None
    resume: _ResumeAction | None = None


@dataclass(frozen=True, slots=True)
class _ResumeAction:
    result: InvocationResult
    callback: InvocationContinuation | None


@dataclass(frozen=True, slots=True)
class _ActionOutcome:
    run: _ActionRun
    result: ActionResult
    next_call: PendingInvocation | None = None


@dataclass(frozen=True, slots=True)
class _InvocationOutcome:
    run: _ActionRun
    resume: _ResumeAction


@dataclass(frozen=True, slots=True)
class _LayerStamp:
    authorization: PresentationAuthorization
    generation: object = field(repr=False)
    spectrum: ObservedSpectrum = field(repr=False, compare=False)
    bands: tuple[BandView, ...] | None = field(repr=False)


class _ActionWork:
    def __init__(self, dispatcher: PresentationDispatcher, apply) -> None:
        self.dispatcher = dispatcher
        self.apply_if_current = apply

    def run(self, stage: _ActionStage) -> _ActionOutcome | _InvocationOutcome:
        run = stage.run
        session = run.runtime
        # This stage is already on the task lane. No callback waits for a new
        # worker or invokes the Qt owner from this thread.
        if stage.invocation is not None:
            if session is None:
                raise ValueError("The scientific invocation has no authorized action session.")
            completed = session.execute(stage.invocation)
            return _InvocationOutcome(run, _ResumeAction(completed, stage.invocation.continuation))

        # A calculation provider sees its executor inputs only; these scoped
        # services belong to the action and continuation callbacks, not to it.
        with ExitStack() as stack:
            collector = stack.enter_context(session.collect()) if session is not None else None
            data = stack.enter_context(run.data_access.open()) if run.data_access is not None else None
            result = self.dispatcher.invoke_authorized(
                run.authorization, run.request, runtime=collector.runtime if collector is not None else None,
                data=data,
                continuation=stage.resume.result if stage.resume is not None else None,
                on_result=stage.resume.callback if stage.resume is not None else None,
            )
        pending = collector.pending if collector is not None else None
        if pending is not None and (result.intents or result.notices):
            raise ValueError("An action must return an empty ActionResult while it has a pending scientific call.")
        return _ActionOutcome(run, result, pending)


class PluginPresentationActionsMixin:
    def _init_plugin_presentation(self) -> None:
        self._presentation = PresentationDispatcher(host_views=_HOST_VIEWS)
        self._presentation_shortcuts = {}
        self._plugin_presentation_job = None
        self._plugin_run = None
        self._plugin_panel_id = None
        self._plugin_workspace = None
        self._plugin_plot_layers = None
        self._plugin_layer_stamps: dict[str, _LayerStamp] = {}
        self._plugin_native_plot = False

    def _presentation_items(self):
        self._presentation_shortcuts = {}
        items = {"toolbar.search": [], "menu.plugins": [], "sidebar.processing": []}
        for target in ("toolbar.search", "menu.plugins"):
            for action in self._presentation.placed_actions(target):
                method = action.method
                key = f"action:{target}:{method.plugin_id}:{method.version}:{method.digest}:{method.contribution_id}"
                self._presentation_shortcuts[key] = (target, action)
                items[target].append((key, action.descriptor.label))
        for panel in self._presentation.panels(target="sidebar.processing"):
            key = f"panel:{panel.id}"
            self._presentation_shortcuts[key] = ("panel", panel.id)
            items["sidebar.processing"].append((key, panel.title))
        return items

    def _invoke_presentation_tool(self, key: str) -> None:
        item = self._presentation_shortcuts.get(key)
        if item is None:
            return
        target, selected = item
        if target == "panel":
            self._show_plugin_panel(selected)
            return
        try:
            self._presentation.authorize(selected.method, target=target)
        except (OSError, ValueError, RecursionError) as exc:
            self.statusBar().showMessage(str(exc), 6000)
            self._refresh_plugin_tools()
            return
        values = ask_action_parameters(self, selected)
        if values is not None:
            self._start_presentation_action(selected, values, target=target)

    @staticmethod
    def _selected_band_views(bands) -> tuple[BandView, ...]:
        if len(bands) > _MAX_BANDS:
            raise ValueError(f"This action accepts at most {_MAX_BANDS} measured bands.")
        return tuple(BandView(
            item.position, item.intensity, item.width, mode=item.mode or None,
            vibration=item.assignment or None, prominence=item.prominence, confidence=item.confidence,
        ) for item in bands)

    def _capture_action_context(self, authorization: PresentationAuthorization, spectrum) -> UIContext:
        view = None
        bands = None
        if spectrum is not None:
            if authorization.allows(SELECTED_SPECTRUM_READ):
                if len(spectrum.x) > _MAX_TRACE_POINTS:
                    raise ValueError(f"This action accepts at most {_MAX_TRACE_POINTS:,} spectral points.")
                view = SpectrumView(tuple(spectrum.x), tuple(spectrum.y), spectrum.x_unit, spectrum.y_unit)
            else:
                # The dispatcher uses only these units for rendering validation;
                # the handler receives no SpectrumView without the read grant.
                view = SpectrumView((0.0,), (0.0,), spectrum.x_unit, spectrum.y_unit)
            if authorization.allows(SELECTED_BANDS_READ):
                selected = self.project.sample_bands.get(spectrum.id)
                if selected is not None:
                    bands = self._selected_band_views(selected)
        artifacts = ()
        if authorization.allows(ARTIFACT_REFERENCES_READ):
            artifacts = tuple(artifact.ref for artifact in self.project.artifacts)
        return UIContext(True, view, bands, artifacts)

    def _start_presentation_action(
        self, action: PresentationAction, values: dict[str, Scalar], *,
        target: str | None = None, panel_id: str | None = None, workspace_id: str | None = None,
    ) -> None:
        job = self._plugin_presentation_job
        if job is not None and job.is_running():
            self.statusBar().showMessage(tr("A plugin command is already running."), 5000)
            return
        try:
            authorization = self._presentation.authorize(
                action.method, target=target, panel_id=panel_id, workspace_id=workspace_id,
            )
            spectrum = self.active_spectrum()
            context = self._capture_action_context(authorization, spectrum)
            document = self.document
            generation, revision = document._generation, document.revision
            focus = document.state.active_spectrum_key
            refs_allowed = authorization.allows(ARTIFACT_REFERENCES_READ)
            may_invoke = refs_allowed and authorization.allows(RUNTIME_INVOKE)
            read_scopes = authorization.data_read_scopes()
            snapshot = ()
            if may_invoke or read_scopes:
                allowed = frozenset(context.artifacts)
                snapshot = tuple(item for item in self.project.artifacts if item.ref in allowed)
            guard = partial(self._presentation.require_current, authorization)
            data_access = None
            if read_scopes:
                def require_current_data() -> None:
                    guard()
                    # Check only the plain document stamp on the worker, not Qt
                    # widgets or live measurement arrays.
                    if (document._generation is not generation or document.revision != revision
                            or document.state.active_spectrum_key != focus):
                        raise JobCancelled()

                data_access = DataAccessSession(snapshot, require_current_data, read_scopes=read_scopes)
            runtime = None
            if may_invoke:
                executor = ScientificStepExecutor(self._ensure_background_releases(), AnalysisDispatcher(
                    registry=self._presentation.registry, store=self._presentation.store,
                ))
                runtime = InvocationSession(executor, snapshot, guard)
        except (OSError, ValueError, RecursionError) as exc:
            self.statusBar().showMessage(str(exc), 6000)
            return
        if job is None:
            job = self._plugin_presentation_job = AnalysisJobController(
                _ActionWork(self._presentation, self._apply_presentation_result), self, lane=self._background_lane,
                task_label="Plugin action",
            )
            job.failed.connect(lambda message, _details: self.statusBar().showMessage(message, 6000))
            job.stale.connect(lambda _outcome: self.statusBar().showMessage(tr("The plugin result is no longer current."), 5000))
            job.runningChanged.connect(lambda busy: None if busy else setattr(self, "_plugin_run", None))
        run = _ActionRun(authorization, ActionRequest(context, values), generation, revision, spectrum,
                         runtime=runtime, data_access=data_access)
        self._plugin_run = run
        self.statusBar().showMessage(f"Running {action.descriptor.label}…")
        job.start(_ActionStage(run))

    def _apply_presentation_result(self, outcome: _ActionOutcome | _InvocationOutcome) -> bool:
        run = outcome.run

        def current() -> bool:
            if (run.generation is not self.document._generation or run.revision != self.document.revision
                    or run.spectrum is not self.active_spectrum()):
                return False
            try:
                if isinstance(outcome, _ActionOutcome):
                    self._presentation.validate_result(run.authorization, outcome.result, run.request.context)
                else:
                    self._presentation.require_current(run.authorization)
                if run.runtime is not None:
                    run.runtime.require_current()
            except (OSError, ValueError, RecursionError):
                return False
            return True

        if not current():
            return False
        if isinstance(outcome, _InvocationOutcome):
            self.statusBar().showMessage(tr("Scientific method complete; continuing the plugin command…"))
            self._plugin_run = run
            self._plugin_presentation_job.start(
                _ActionStage(run, resume=outcome.resume), task_label="Resume plugin action", after_result=True,
            )
            return True
        if outcome.next_call is not None:
            if run.runtime is None:
                return False
            try:
                run.runtime.mark_queued(outcome.next_call)
            except ValueError:
                return False
            method_id = outcome.next_call.method.contribution_id
            self.statusBar().showMessage(f"Queued scientific method: {method_id}…")
            self._plugin_run = run
            # The predecessor is delivering its outcome on the owner thread.
            # The lane keeps its slot until drain, then starts this queued stage.
            self._plugin_presentation_job.start(
                _ActionStage(run, outcome.next_call), task_label=f"Invoke {method_id}", after_result=True,
            )
            return True
        result = outcome.result
        layer_ids = {item.layer_id for item in result.intents if isinstance(item, ShowPlotLayer)}
        if len(set(self._plugin_layer_stamps) | layer_ids) > _MAX_PLUGIN_LAYERS:
            self.statusBar().showMessage(tr("Too many plugin overlays. Clear them from the Plugins menu and try again."), 6500)
            return True
        artifact_refs = []
        for intent in result.intents:
            if isinstance(intent, OpenPanel):
                self._show_plugin_panel(intent.panel_id)
            elif isinstance(intent, ShowArtifact):
                artifact_refs.append(intent.artifact)
            elif isinstance(intent, ShowPlotLayer):
                self._set_plugin_layer(intent, run)
        if result.notices:
            self.statusBar().showMessage(" · ".join(result.notices), 6500)
        else:
            self.statusBar().showMessage(tr("Plugin command finished."), 3500)
        self._open_plugin_result(tuple(dict.fromkeys(artifact_refs)), still_current=current)
        return True

    def _open_plugin_result(
        self, choices: tuple[ArtifactRef, ...], *, title: str = "Plugin result", still_current=None,
    ) -> None:
        if not choices:
            return
        if len(choices) == 1:
            if still_current is None or still_current():
                self._show_scientific_results(choices[0], read_only=True)
            return
        artifacts = {artifact.ref: artifact for artifact in self.project.artifacts}
        names = {f"{index}. {artifacts[ref].title}": ref
                 for index, ref in enumerate(choices, start=1) if ref in artifacts}
        if names:
            selected, accepted = QInputDialog.getItem(self, title, "Saved result:", list(names), editable=False)
            if accepted and selected in names and (still_current is None or still_current()):
                self._show_scientific_results(names[selected], read_only=True)

    def _make_plugin_panel(self, panel_id: str, *, close=None, workspace_id: str | None = None) -> PluginPanelView:
        panel = self._presentation.panel(panel_id)
        return PluginPanelView(
            panel, self._presentation.panel_actions(panel_id),
            lambda action, values: self._start_presentation_action(
                action, values, panel_id=panel_id, workspace_id=workspace_id,
            ),
            lambda result: self._show_plugin_panel_result(panel_id, result), close=close,
        )

    def _show_plugin_panel_result(self, panel_id: str, result: PanelResultView) -> None:
        generation, revision = self.document._generation, self.document.revision

        def current():
            if self.document._generation is not generation or self.document.revision != revision:
                return False
            try:
                return result in self._presentation.panel(panel_id).result_views
            except (OSError, ValueError, RecursionError):
                return False

        if not current():
            return
        choices = tuple(item.ref for item in self.project.artifacts if item.ref.kind == result.artifact_kind)
        if choices:
            self._open_plugin_result(choices, title=result.title, still_current=current)
        else:
            self.statusBar().showMessage(tr("There are no saved results of this type."), 5000)

    def _show_plugin_panel(self, panel_id: str) -> None:
        try:
            editor = self._make_plugin_panel(panel_id, close=self._close_plugin_panel)
        except (OSError, ValueError, RecursionError) as exc:
            self.statusBar().showMessage(str(exc), 6000)
            return
        self._plugin_panel_id = panel_id
        self.right_tabs.setCurrentWidget(self.action_bar)
        self.action_bar.set_plugin_editor(editor)

    def _close_plugin_panel(self) -> None:
        run = self._plugin_run
        if run is not None and run.authorization.panel_id == self._plugin_panel_id and self._plugin_panel_id is not None:
            self._plugin_presentation_job.cancel()
        self._plugin_panel_id = None
        self.action_bar.set_plugin_editor(None)

    def _choose_plugin_workspace(self) -> None:
        entries = {f"{view.title} [{view.id}]": view for view in self._presentation.workspaces()}
        if not entries:
            return
        choice, accepted = QInputDialog.getItem(self, "Plugin workspaces", "Workspace:", list(entries), editable=False)
        if not accepted or choice not in entries:
            return
        workspace = entries[choice]
        if not any(item is workspace for item in self._presentation.workspaces()):
            return
        if self._plugin_workspace is not None:
            self._plugin_workspace.close()
        dialog = QDialog(self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setWindowTitle(workspace.title)
        dialog.resize(780, 560)
        body = QWidget()
        layout = QVBoxLayout(body)
        columns = QHBoxLayout()
        regions = {name: QVBoxLayout() for name in ("main", "sidebar", "bottom")}
        columns.addLayout(regions["main"], 2)
        if any(view.region == "sidebar" for view in workspace.views):
            columns.addLayout(regions["sidebar"], 1)
        layout.addLayout(columns, 1)
        layout.addLayout(regions["bottom"])
        for view in workspace.views:
            if view.kind == "panel":
                try:
                    widget = self._make_plugin_panel(view.view_id, workspace_id=workspace.id)
                except (OSError, ValueError, RecursionError):
                    dialog.deleteLater()
                    return
            else:
                name = "Scientific results…" if view.view_id == "scientific-results" else "Show Processing"
                widget = QPushButton(name)
                if view.view_id == "scientific-results":
                    widget.clicked.connect(lambda: self._show_scientific_results())
                else:
                    widget.clicked.connect(lambda: self.right_tabs.setCurrentWidget(self.action_bar))
            regions[view.region].addWidget(widget)
        scroll = QScrollArea(dialog)
        scroll.setWidgetResizable(True)
        scroll.setWidget(body)
        QVBoxLayout(dialog).addWidget(scroll)
        self._plugin_workspace = dialog

        def closed(_result):
            if self._plugin_workspace is dialog:
                self._plugin_workspace = None
                run = self._plugin_run
                if run is not None and run.authorization.workspace_id == workspace.id:
                    self._plugin_presentation_job.cancel()

        dialog.finished.connect(closed)
        dialog.show()

    def _set_plugin_layer(self, intent: ShowPlotLayer, run: _ActionRun) -> None:
        if run.spectrum is None:
            return
        if self._plugin_plot_layers is None:
            from vibrational_finder.ui.plugin_plot_layers import PluginPlotLayers

            self._plugin_plot_layers = PluginPlotLayers(self.spectrum_plot)
        self._plugin_plot_layers.set_layer(intent.layer_id, intent.data, project=self.project, spectrum=run.spectrum)
        self._plugin_layer_stamps[intent.layer_id] = _LayerStamp(
            run.authorization, run.generation, run.spectrum, run.request.context.bands,
        )
        self._redraw_plugin_layers(self._plugin_native_plot)

    def _redraw_plugin_layers(self, native_view: bool) -> None:
        self._plugin_native_plot = native_view
        if self._plugin_plot_layers is None:
            return
        spectrum = self.active_spectrum()
        for layer_id, stamp in tuple(self._plugin_layer_stamps.items()):
            stale = stamp.generation is not self.document._generation or spectrum is not stamp.spectrum
            if not stale and spectrum is not None and stamp.authorization.allows(SELECTED_BANDS_READ):
                try:
                    saved_bands = self.project.sample_bands.get(spectrum.id)
                    current = None if saved_bands is None else self._selected_band_views(saved_bands)
                    stale = current != stamp.bands
                except ValueError:
                    stale = True
            if stale:
                self._plugin_plot_layers.remove_layer(layer_id)
                del self._plugin_layer_stamps[layer_id]
        self._plugin_plot_layers.redraw(project=self.project, spectrum=spectrum, native_view=native_view)
        from vibrational_finder.ui.finder_menu import set_plugin_overlay_cleanup_available

        set_plugin_overlay_cleanup_available(self, bool(self._plugin_layer_stamps))

    def _restore_plugin_layers_on_native_draw(self) -> None:
        if self._plugin_layer_stamps:
            settings = self._plot_display_settings()
            self._redraw_plugin_layers(not settings.normalized and not settings.stacked)

    def _refresh_presentation_permissions(self) -> None:
        if self._plugin_run is not None:
            try:
                self._presentation.require_current(self._plugin_run.authorization)
            except (OSError, ValueError, RecursionError):
                self._plugin_presentation_job.cancel()
        if self._plugin_panel_id is not None:
            panel_id = self._plugin_panel_id
            self._close_plugin_panel()
            if any(panel.id == panel_id for panel in self._presentation.panels()):
                self._show_plugin_panel(panel_id)
        if self._plugin_workspace is not None:
            self._plugin_workspace.close()
        for layer_id, stamp in tuple(self._plugin_layer_stamps.items()):
            try:
                self._presentation.require_layer(stamp.authorization, layer_id)
            except (OSError, ValueError, RecursionError):
                self._plugin_plot_layers.remove_layer(layer_id)
                del self._plugin_layer_stamps[layer_id]
        self._redraw_plugin_layers(self._plugin_native_plot)
        self._refresh_plugin_tools()

    def _clear_plugin_overlays(self) -> None:
        if self._plugin_plot_layers is not None:
            from vibrational_finder.ui.finder_menu import set_plugin_overlay_cleanup_available

            self._plugin_plot_layers.clear()
            self._plugin_layer_stamps.clear()
            set_plugin_overlay_cleanup_available(self, False)

    def _cancel_presentation_selection(self) -> None:
        if self._plugin_presentation_job is not None:
            self._plugin_presentation_job.cancel()
        self._clear_plugin_overlays()
