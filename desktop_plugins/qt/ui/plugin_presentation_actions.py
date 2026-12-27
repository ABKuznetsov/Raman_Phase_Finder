"""Use the existing desktop, task lane and plot for declarative UI plugins."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QHBoxLayout, QInputDialog, QPushButton, QScrollArea, QVBoxLayout, QWidget

from vibrational_finder.interface_model.language import tr
from vibrational_finder.interface_model.plugin_presentation import (
    HOST_VIEWS, panel_actions, panel_result_views, plugin_catalog, workspace_choices,
)
from vibrational_finder.plugin_api.frontend import PluginActionRoute
from vibrational_finder.plugin_host.presentation_work import (
    MAX_PLUGIN_LAYERS, InvocationOutcome, PluginLayerOrigin, PresentationOutcome, PresentationRun, PresentationStage,
    PresentationWork, prepare_action, selected_band_views,
)
from vibrational_finder.plugin_api.background import Scalar
from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.plugin_api.ui import (
    OpenPanel, PanelResultView, ShowArtifact, ShowPlotLayer, ShowPanelTable,
)
from vibrational_finder.plugin_host.presentation_dispatch import (
    PresentationAction, PresentationDispatcher,
)
from vibrational_finder.plugins.permissions import SELECTED_BANDS_READ
from vibrational_finder.ui.analysis_job_controller import AnalysisJobController
from vibrational_finder.ui.plugin_panel_view import PluginPanelView, ask_action_parameters


class PluginPresentationActionsMixin:
    def _init_plugin_presentation(self) -> None:
        self._presentation = PresentationDispatcher(host_views=frozenset(HOST_VIEWS))
        self._presentation_shortcuts = {}
        self._plugin_presentation_job = None
        self._plugin_run = None
        self._plugin_panel_id = None
        self._plugin_tabs = {}
        self._plugin_workspace = None
        self._plugin_plot_layers = None
        self._plugin_layer_stamps: dict[str, PluginLayerOrigin] = {}
        self._plugin_native_plot = False

    def _presentation_items(self):
        self._presentation_shortcuts = {}
        items = {"toolbar.search": [], "menu.plugins": [], "sidebar.processing": []}
        catalog = plugin_catalog(self._presentation)
        self._sync_plugin_tabs(catalog)
        for action in catalog.actions:
            route = action.route
            if route.target is None:
                continue
            method = route.method
            key = f"action:{route.target}:{method.plugin_id}:{method.version}:{method.digest}:{method.contribution_id}"
            self._presentation_shortcuts[key] = (route.target, PresentationAction(method, action.descriptor))
            items[route.target].append((key, tr(action.descriptor.label)))
        for panel in catalog.panels:
            if panel.target_id == "sidebar.processing":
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

    def _start_presentation_action(
        self, action: PresentationAction, values: dict[str, Scalar], *,
        target: str | None = None, panel_id: str | None = None, workspace_id: str | None = None,
    ) -> None:
        job = self._plugin_presentation_job
        if job is not None and job.is_running():
            self.statusBar().showMessage(tr("A plugin command is already running."), 5000)
            return
        try:
            route = PluginActionRoute(action.method, target, panel_id, workspace_id)
            run = prepare_action(self._presentation, route, self.document, self.active_spectrum(), values,
                                 self._ensure_background_releases)
        except (OSError, ValueError, RecursionError) as exc:
            self.statusBar().showMessage(str(exc), 6000)
            return
        if job is None:
            job = self._plugin_presentation_job = AnalysisJobController(
                PresentationWork(self._presentation, self._apply_presentation_result), self, lane=self._background_lane,
                task_label="Plugin action",
            )
            job.failed.connect(lambda message, _details: self.statusBar().showMessage(message, 6000))
            job.stale.connect(lambda _outcome: self.statusBar().showMessage(tr("The plugin result is no longer current."), 5000))
            job.runningChanged.connect(lambda busy: None if busy else setattr(self, "_plugin_run", None))
        self._plugin_run = run
        self.statusBar().showMessage(tr("Running {action}…").format(action=tr(action.descriptor.label)))
        job.start(PresentationStage(run))

    def _apply_presentation_result(self, outcome: PresentationOutcome | InvocationOutcome) -> bool:
        run = outcome.run

        revision = run.revision

        def current() -> bool:
            if (run.generation is not self.document._generation or revision != self.document.revision
                    or run.spectrum is not self.active_spectrum()):
                return False
            try:
                if isinstance(outcome, PresentationOutcome):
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
        if isinstance(outcome, InvocationOutcome):
            self.statusBar().showMessage(tr("Scientific method complete; continuing the plugin command…"))
            self._plugin_run = run
            self._plugin_presentation_job.start(
                PresentationStage(run, resume=outcome.resume), task_label="Resume plugin action", after_result=True,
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
                PresentationStage(run, outcome.next_call), task_label=f"Invoke {method_id}", after_result=True,
            )
            return True
        result = outcome.result
        layer_ids = {item.layer_id for item in result.intents if isinstance(item, ShowPlotLayer)}
        if len(set(self._plugin_layer_stamps) | layer_ids) > MAX_PLUGIN_LAYERS:
            self.statusBar().showMessage(tr("Too many plugin overlays. Clear them from the Plugins menu and try again."), 6500)
            return True
        run.commit_storage(self.document)
        if revision != self.document.revision:
            revision = self.document.revision
            self._refresh_project_tree()
        artifact_refs = []
        for intent in result.intents:
            if isinstance(intent, OpenPanel):
                self._show_plugin_panel(intent.panel_id)
            elif isinstance(intent, ShowArtifact):
                artifact_refs.append(intent.artifact)
            elif isinstance(intent, ShowPlotLayer):
                self._set_plugin_layer(intent, run)
        # A table may precede its layer in the response.
        for intent in result.intents:
            if isinstance(intent, ShowPanelTable) and intent.panel_id in self._plugin_tabs:
                if self._plugin_plot_layers is not None:
                    self._plugin_plot_layers.bind_table(intent)
                self._plugin_tabs[intent.panel_id][0].widget().show_table(intent)
        if result.notices:
            self.statusBar().showMessage(" · ".join(result.notices), 6500)
        else:
            self._plugin_completion_notice = tr("Plugin command finished.")
            self.statusBar().showMessage(self._plugin_completion_notice, 3500)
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

    def _sync_plugin_tabs(self, catalog):
        desired = {panel.id: (panel, panel_actions(catalog.actions, panel.id))
                   for panel in catalog.panels if panel.target_id == "sidebar.tab"}
        for key, (page, signature) in tuple(self._plugin_tabs.items()):
            if desired.get(key) != signature:
                if self._plugin_plot_layers is not None:
                    self._plugin_plot_layers.detach_table(key)
                self.right_tabs.removeTab(self.right_tabs.indexOf(page))
                page.deleteLater()
                del self._plugin_tabs[key]
        for key, signature in desired.items():
            panel, actions = signature
            if key not in self._plugin_tabs and actions:
                page = QScrollArea()
                page.setObjectName("processingScroll")
                page.viewport().setObjectName("processingViewport")
                page.viewport().setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
                page.setWidgetResizable(True)
                page.setWidget(self._make_plugin_panel(key))
                page.widget().rowPicked.connect(self._select_plugin_point)
                index = self.right_tabs.addTab(page, panel.title.replace("&", "&&"))
                self.right_tabs.setTabToolTip(index, panel.title)
                self._plugin_tabs[key] = page, signature

    def _make_plugin_panel(self, panel_id: str, *, close=None, workspace_id: str | None = None) -> PluginPanelView:
        catalog = plugin_catalog(self._presentation)
        panel = next((panel for panel in catalog.panels if panel.id == panel_id), None)
        if panel is None:
            raise ValueError("The selected plugin panel is not available.")
        actions = tuple(PresentationAction(action.route.method, action.descriptor)
                        for action in panel_actions(catalog.actions, panel_id))
        return PluginPanelView(
            panel, actions,
            lambda action, values: self._start_presentation_action(
                action, values, panel_id=panel_id, workspace_id=workspace_id,
            ),
            lambda result: self._show_plugin_panel_result(panel_id, result), close=close,
            create_reference=lambda payload: self.source_settings_panel.add_reference(payload=payload),
        )

    def _show_plugin_panel_result(self, panel_id: str, result: PanelResultView) -> None:
        generation, revision = self.document._generation, self.document.revision

        def current():
            if self.document._generation is not generation or self.document.revision != revision:
                return False
            try:
                return result in panel_result_views(self._presentation.panel(panel_id))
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
        if panel_id in self._plugin_tabs:
            self.right_tabs.setCurrentWidget(self._plugin_tabs[panel_id][0])
            return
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
        entries = workspace_choices(self._presentation.workspaces())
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
                name = tr(HOST_VIEWS[view.view_id])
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

    def _select_plugin_point(self, data, index, hidden):
        if self._plugin_plot_layers is not None:
            self._plugin_plot_layers.select_row(data, index, hidden)

    def _select_plugin_row(self, data, index):
        entry = self._plugin_tabs.get(data.panel_id)
        if entry is None:
            return False
        page = entry[0]
        panel = page.widget()
        if not panel.select_plot_row(data, index):
            return False
        self.right_tabs.setCurrentWidget(page)
        page.ensureWidgetVisible(panel.detail if not panel.detail.isHidden() else panel.table, 0, 8)
        return True

    def _set_plugin_layer(self, intent: ShowPlotLayer, run: PresentationRun) -> None:
        if intent.data.standalone is not (run.spectrum is None):
            return
        if self._plugin_plot_layers is None:
            from vibrational_finder.ui.plugin_plot_layers import PluginPlotLayers

            self._plugin_plot_layers = PluginPlotLayers(self.spectrum_plot, self._select_plugin_row)
        self._plugin_plot_layers.set_layer(intent.layer_id, intent.data, project=self.project, spectrum=run.spectrum)
        self._plugin_layer_stamps[intent.layer_id] = PluginLayerOrigin.from_run(run)
        self._redraw_plugin_layers(self._plugin_native_plot)

    def _redraw_plugin_layers(self, native_view: bool) -> None:
        self._plugin_native_plot = native_view
        key = (self.document._generation, getattr(self.active_spectrum(), "id", None))
        if getattr(self, "_plugin_table_selection", None) != key:
            for page, _ in self._plugin_tabs.values():
                page.widget().clear_table()
            self._plugin_table_selection = key
        if self._plugin_plot_layers is None:
            return
        spectrum = self.active_spectrum()
        for layer_id, stamp in tuple(self._plugin_layer_stamps.items()):
            stale = stamp.generation is not self.document._generation or spectrum is not stamp.spectrum
            if not stale and spectrum is not None and stamp.authorization.allows(SELECTED_BANDS_READ):
                try:
                    saved_bands = self.project.sample_bands.get(spectrum.id)
                    current = None if saved_bands is None else selected_band_views(saved_bands)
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
