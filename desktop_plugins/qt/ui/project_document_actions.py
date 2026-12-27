from __future__ import annotations

from html import escape
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QFileDialog, QInputDialog, QMessageBox, QPushButton

from vibrational_finder.ui import language as i18n
from vibrational_finder.io import PORTABLE_PROJECT_SUFFIX, load_project
from vibrational_finder.interface_model.project_close import ProjectClose
from vibrational_finder.metadata import APP_NAME
from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.project_document import snapshot_project
from vibrational_finder.project_gui_bridge import project_open_filter, project_save_filter, project_save_path
from vibrational_finder.project_state import VibrationalProjectState
from vibrational_finder.raman_product import require_raman_project
from vibrational_finder.ui.background_task import BackgroundTaskHandle
from vibrational_finder.ui.project_plugin_notice import ProjectPluginNotice, project_plugin_notices
from vibrational_finder.ui.workspace_preferences import (
    LAST_IMPORT_DIRECTORY_KEY,
    LAST_PROJECT_DIRECTORY_KEY,
    LAST_PROJECT_SAVE_DIRECTORY_KEY,
)


class ProjectDocumentActionsMixin:
    """Project actions; only complete snapshots cross the worker boundary."""

    def _init_project_file_actions(self) -> None:
        self._project_file_job: BackgroundTaskHandle | None = None
        self._project_file_jobs: list[BackgroundTaskHandle] = []
        self._project_file_operation: str | None = None
        self._project_open_done = None
        self._project_close = ProjectClose()
        self._project_open_cancel = i18n.caption(QPushButton(self), "Cancel opening")
        self.statusBar().addPermanentWidget(self._project_open_cancel)
        self._project_open_cancel.hide()
        self._project_plugin_notice = i18n.caption(QPushButton(self), "Project plugins…")
        self._project_plugin_notice.setObjectName("projectPluginNotice")
        self.statusBar().addPermanentWidget(self._project_plugin_notice)
        self._project_plugin_notice.hide()

    def new_project(self) -> None:
        from vibrational_finder.ui.plot_display_actions import saved_finder_plot_settings

        project = VibrationalProjectState()
        project.ui.plot_view_settings.update(saved_finder_plot_settings())
        self.apply_project_state(project, path=None, take_ownership=True)

    def request_new_project(self) -> bool:
        if self._project_file_busy():
            return False
        return self._request_document_replacement("create a new project", self.new_project)

    def request_raman_maps(self, index=None):
        from vibrational_finder.apps.map_workspace import document_maps
        from vibrational_finder.ui.map_dialog import MapDialog

        if self._project_file_busy() or self._folder_import_job is not None:
            return
        if self.project.maps:
            self.map_tabs.show_map(index)
            return
        editor = document_maps(self.document)
        try:
            dialog = MapDialog(self, editor)
            if dialog.exec():
                self._refresh_project_tree()
                if dialog.added:
                    self.map_tabs.activate_extracted(dialog.added)
                elif self.project.maps:
                    self.map_tabs.show_map(editor.index)
                self.statusBar().showMessage(i18n.tr("Maps in project · {n}   |   File → Raman maps (2D/3D)…")
                                             .replace("{n}", str(len(self.project.maps))), 8000)
            dialog.deleteLater()
        finally:
            editor.close()

    def request_open_project(self, *, history=False) -> bool:
        if self._project_file_busy():
            return False
        path, _selected_filter = QFileDialog.getOpenFileName(
            self,
            i18n.tr("Open project version…" if history else "Open Raman project"),
            self.workspace_preferences.last_directory(
                LAST_PROJECT_DIRECTORY_KEY, LAST_PROJECT_SAVE_DIRECTORY_KEY, LAST_IMPORT_DIRECTORY_KEY,
            ),
            project_open_filter(),
        )
        if not path:
            return False
        if history:
            from vibrational_finder.io import project_history

            try:
                versions = project_history(path)
                labels = [v.label for v in versions]
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, i18n.tr("Project history"), i18n.tr(str(exc)))
                return False
            if not labels:
                return False
            label, ok = QInputDialog.getItem(self, i18n.tr("Project history"),
                i18n.tr("Choose a saved version. The latest is first."), labels, 0, False)
            if not ok:
                return False
            if label != labels[0]:
                return self.request_open_project_path(Path(path), revision=versions[labels.index(label)].number)
        return self.request_open_project_path(Path(path))

    def request_open_project_path(self, path: Path, *, done=None, revision=None) -> bool:
        if self._project_file_busy():
            return False
        return self._request_document_replacement(
            "open another project", lambda: self._start_project_open(Path(path), done, revision), on_abort=done,
            before_save=self._cancel_project_workflow,
        )

    def _cancel_project_workflow(self) -> None:
        if (workflow_controller := getattr(self, "_workflow_pipeline_job", None)) is not None:
            workflow_controller.cancel()

    def _start_project_open(self, source: Path, done, saved_version=None) -> None:
        source = source.absolute()
        self._cancel_folder_import(announce=False)
        self._cancel_analysis_jobs()
        # An independent Open waits for the worker to drain, not for success.
        self._cancel_project_workflow()
        current, revision = self.document.state, self.document.revision
        self._project_open_done = done

        def apply(restored: VibrationalProjectState) -> None:
            if self.document.state is not current or self.document.revision != revision:
                self.statusBar().showMessage(i18n.tr("Project changed while opening; the current project was kept."), 8000)
                return
            self._install_opened_project(restored, source)
            if saved_version is not None:
                self.document.mark_changed()
                self.statusBar().showMessage(i18n.tr("Earlier version opened. Save to create a new version."), 8000)

        self._start_project_file_job("Open", source, lambda: load_project(source, revision=saved_version, lazy=True), apply)

    def request_save_project(self, *, after_save=None, on_abort=None, before_save=None, save_as=False) -> bool:
        self.project_notes.flush()
        if self._project_file_busy():
            return False
        target = None if save_as else self.document.path
        new_file = target is None
        if target is None:
            directory = self.workspace_preferences.last_directory(
                LAST_PROJECT_SAVE_DIRECTORY_KEY, LAST_PROJECT_DIRECTORY_KEY, LAST_IMPORT_DIRECTORY_KEY,
            )
            default = Path(directory) / f"raman_project{PORTABLE_PROJECT_SUFFIX}"
            path, _selected_filter = QFileDialog.getSaveFileName(
                self,
                i18n.tr("Save project as…" if save_as else "Save Raman project"),
                str(default),
                project_save_filter(),
                options=QFileDialog.Option.DontConfirmOverwrite,
            )
            if not path:
                return False
            target = Path(project_save_path(path))
            if target.exists():
                QMessageBox.warning(self, i18n.tr("Save project"), i18n.tr("Choose a new file name."))
                return False
        if before_save is not None:
            before_save()
        self.collect_project_state()
        request = self.document.prepare_save(target, overwrite=not new_file)

        def apply(saved: Path) -> None:
            if not self.document.complete_save(request, saved):
                if on_abort is not None:
                    on_abort()
                return
            self.workspace_preferences.remember_directory(LAST_PROJECT_SAVE_DIRECTORY_KEY, saved.parent)
            if self.document.dirty:
                self.statusBar().showMessage(i18n.tr("Project saved; newer changes are still unsaved."), 8000)
                if on_abort is not None:
                    on_abort()
                return
            self.statusBar().showMessage(i18n.tr("Project saved: {path}").replace("{path}", str(saved)), 8000)
            if after_save is not None:
                after_save()

        self._start_project_file_job("Save", target, request.write, apply, on_abort)
        return True

    def _project_file_busy(self) -> bool:
        if self._close_after_folder_import:
            return True
        if self._project_file_job is None:
            return False
        self.statusBar().showMessage(i18n.tr("Wait for the current project operation to finish."), 4000)
        return True

    def _start_project_file_job(self, operation, path, task, apply, on_failure=None) -> None:
        handle = BackgroundTaskHandle(task, self)
        self._project_file_job = handle
        self._project_file_jobs.append(handle)
        self._project_file_operation = operation
        self._project_open_cancel.setVisible(operation == "Open")
        progress = "Opening project: {name}" if operation == "Open" else "Saving project: {name}"
        self.statusBar().showMessage(i18n.tr(progress).replace("{name}", path.name))

        def finish(result=None, error=None) -> None:
            if self._project_file_job is not handle:
                return
            done = self._reset_project_file_job()
            try:
                if error is None:
                    apply(result)
                else:
                    self.statusBar().showMessage(i18n.tr(f"{operation} project failed"), 8000)
                    title = i18n.tr(f"{operation} project")
                    message = i18n.tr(f"Could not {operation.lower()} project:")
                    QMessageBox.warning(self, title, f"{message}\n{path}\n\n{i18n.tr(str(error))}")
                    if on_failure is not None:
                        on_failure()
            finally:
                if done is not None:
                    done()

        handle.finished.connect(finish)
        handle.failed.connect(lambda error, _details: finish(error=error))
        handle.drained.connect(lambda: self._project_file_jobs.remove(handle))
        self._background_lane.submit(handle)

    def _reset_project_file_job(self):
        self._project_file_job = None
        self._project_file_operation = None
        self._project_open_cancel.hide()
        done, self._project_open_done = self._project_open_done, None
        return done

    def _cancel_project_open(self) -> None:
        if self._project_file_operation != "Open":
            return
        handle = self._project_file_job
        done = self._reset_project_file_job()
        self._background_lane.cancel(handle)
        self.statusBar().showMessage(i18n.tr("Opening cancelled; the current project was kept."), 8000)
        if done is not None:
            done()

    def open_project_path(self, path: Path) -> VibrationalProjectState:
        source = Path(path).absolute()
        restored = load_project(source, lazy=True)
        self._install_opened_project(restored, source)
        return self.project

    def _install_opened_project(self, restored: VibrationalProjectState, source: Path) -> None:
        self.apply_project_state(restored, path=None if restored._legacy_archive else source, take_ownership=True)
        self.workspace_preferences.remember_directory(LAST_PROJECT_DIRECTORY_KEY, source.parent)
        if restored._legacy_archive:
            self.statusBar().showMessage(i18n.tr("Legacy project opened. Save it as a new file."), 8000)
            return
        message = (i18n.tr("Project opened. Saved results are available; some plugins are needed to repeat the calculation.")
                   if not self._project_plugin_notice.isHidden() else i18n.tr("Project opened: {path}").replace("{path}", str(source)))
        if restored.maps:
            message += "   ·   " + i18n.tr("Maps in project · {n}   |   File → Raman maps (2D/3D)…").replace(
                "{n}", str(len(restored.maps)))
        self.statusBar().showMessage(message, 8000)

    def _refresh_project_plugin_notice(self) -> tuple[ProjectPluginNotice, ...]:
        notices = project_plugin_notices(self.project)
        if notices:
            count = len(notices)
            self._project_plugin_notice.setText(f"Project plugins: {count} unavailable")
            lines = [escape(notice.label) for notice in notices[:5]]
            if count > 5:
                lines.append(f"… and {count - 5} more")
            self._project_plugin_notice.setToolTip("<p>Saved results can be viewed without these plugins:<br>"
                                                   + "<br>".join(lines) + "</p>")
        self._project_plugin_notice.setVisible(bool(notices))
        return notices

    def _show_scientific_results(
        self, artifact_ref: ArtifactRef | None = None, *, read_only: bool = False,
    ) -> None:
        from vibrational_finder.scientific_results_controller import ScientificResultsController
        from vibrational_finder.interface_model.scientific_results import CAPTURE_OPERATIONS, available_capture
        from vibrational_finder.plugin_api.frontend import CAPTURE_BANDS, CAPTURE_PHASES, CAPTURE_REFERENCES, CAPTURE_SPECTRUM
        from vibrational_finder.ui.scientific_results_dialog import ScientificResultsDialog

        controller = ScientificResultsController(self.document)
        if artifact_ref is not None:
            try:
                controller.resolve(artifact_ref)
            except ValueError as exc:
                self.statusBar().showMessage(str(exc), 5000)
                return
        if read_only:
            dialog = ScientificResultsDialog(self, read_only=True)
            dialog.set_artifacts(controller.results())
            if artifact_ref is not None:
                dialog.select_ref(artifact_ref)
            try:
                dialog.exec()
            finally:
                dialog.deleteLater()
            return

        from vibrational_finder.ui.custom_analysis_actions import CustomAnalysisFlow
        from vibrational_finder.ui.workflow_pipeline_actions import WorkflowPipelineFlow

        generation = self.document._generation
        dialog = ScientificResultsDialog(self)

        def refresh():
            dialog.set_artifacts(controller.results())
            spectrum = self.active_spectrum()
            spectrum_id = spectrum.id if spectrum is not None else None
            available = available_capture(controller, spectrum_id)
            dialog.set_capture_enabled(
                CAPTURE_SPECTRUM in available, bands=CAPTURE_BANDS in available,
                references=CAPTURE_REFERENCES in available, accepted_phases=CAPTURE_PHASES in available,
            )

        def apply(operation, *args):
            if self.document._generation is not generation:
                dialog.set_status("The project changed. Close and reopen Scientific results.")
                return
            try:
                result = operation(*args)
            except ValueError as exc:
                dialog.set_status(str(exc))
                return
            refresh()
            if isinstance(result, ArtifactRef):
                dialog.select_ref(result)
            dialog.set_status("Result added. Save the project to keep it.")

        def capture(action):
            spectrum = self.active_spectrum()
            spectrum_id = spectrum.id if spectrum is not None else None
            if action in available_capture(controller, spectrum_id):
                apply(CAPTURE_OPERATIONS[action], controller, spectrum_id)

        dialog.captureSpectrumRequested.connect(lambda: capture(CAPTURE_SPECTRUM))
        dialog.captureBandsRequested.connect(lambda: capture(CAPTURE_BANDS))
        dialog.captureReferencesRequested.connect(lambda: capture(CAPTURE_REFERENCES))
        dialog.captureAcceptedPhasesRequested.connect(lambda: capture(CAPTURE_PHASES))
        dialog.summarizeRequested.connect(lambda ref: apply(controller.summarize_spectrum, ref))
        custom = CustomAnalysisFlow(self, dialog, refresh)
        workflow = WorkflowPipelineFlow(self, dialog, refresh)
        refresh()
        if artifact_ref is not None:
            dialog.select_ref(artifact_ref)
        try:
            dialog.exec()
        finally:
            workflow.close()
            custom.close()
            dialog.deleteLater()

    def _show_project_plugin_notice(self) -> None:
        notices = self._refresh_project_plugin_notice()
        if not notices:
            return
        dialog = QMessageBox(self)
        i18n.caption(dialog, "Project plugins", "setWindowTitle")
        dialog.setIcon(QMessageBox.Icon.Information)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(i18n.tr("Saved results are available. Plugins are required only to repeat the original calculation."))
        exact = [f"{item.method}: {item.label}" for item in notices[:3]]
        if len(notices) > 3:
            exact.append("See Details for the full list.")
        builtin = dict.fromkeys(item.builtin_instruction for item in notices)
        dialog.setInformativeText(
            "\n".join(exact)
            + "\n\nInstall the required version in Manage plugins, or enable and allow it if already installed."
            + "\n\nAvailable options:\n"
            + "\n".join(builtin)
        )
        dialog.setDetailedText("\n".join(
            f"{item.method}: {item.label}" + (f"\nBuild SHA-256: {item.build}" if item.build else "")
            for item in notices
        ))
        manage = dialog.addButton(i18n.tr("Manage plugins…"), QMessageBox.ButtonRole.ActionRole)
        close = dialog.addButton(QMessageBox.StandardButton.Close)
        dialog.setDefaultButton(close)
        dialog.exec()
        if dialog.clickedButton() is manage:
            self._show_plugin_manager()

    def save_project_path(self, path: Path | None = None) -> Path:
        target = Path(path) if path is not None else self.document.path
        if target is None:
            raise ValueError("A project path is required for the first save.")
        self.collect_project_state()
        request = self.document.prepare_save(target)
        saved = request.write()
        self.document.complete_save(request, saved)
        self.workspace_preferences.remember_directory(LAST_PROJECT_SAVE_DIRECTORY_KEY, saved.parent)
        return saved

    def collect_project_state(self) -> VibrationalProjectState:
        self.project_notes.flush()
        self.project.ui.tree_expansion_state = dict(self.project_tree.expansion_state())
        return self.project

    def apply_project_state(
        self, state: VibrationalProjectState, *, path: Path | None = None, take_ownership: bool = False,
    ) -> None:
        require_raman_project(state)
        self._cancel_folder_import(announce=False)
        self._cancel_project_open()
        if (match_controller := getattr(self, "plugin_match_job_controller", None)) is not None:
            match_controller.cancel()
        if (custom_controller := getattr(self, "_custom_analysis_job", None)) is not None:
            custom_controller.cancel()
        self._cancel_project_workflow()
        restored = state if take_ownership else snapshot_project(state)
        self.document.replace_state(restored, path=path)
        self._display_document()

    def navigate_project(self, direction):
        self.project_notes.flush()
        if not self.document.workbench.history.available(direction):
            return
        self._cancel_folder_import(announce=False)
        self._cancel_project_open()
        self._cancel_project_workflow()
        try:
            self.document.navigate(direction)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, APP_NAME, str(exc))
            return
        self._display_document()

    def _display_document(self):
        self.map_tabs.reset()
        self.project = self.document.state
        if hasattr(self, "_analysis_project_replaced"):
            self._analysis_project_replaced()

        ui = self.project.ui
        self._sync_plot_display_controls()
        self._sync_all_black_button()

        blocked = self.project_tree.blockSignals(True)
        try:
            self._refresh_project_tree()
            self.project_tree.restore_expansion_state(ui.tree_expansion_state)
        finally:
            self.project_tree.blockSignals(blocked)
        self._apply_plot_aspect()
        self.set_active_spectrum(self.project.active_spectrum_key, prepare_gain=False)
        self._sync_plot_settings_dialog()
        self.setWindowTitle(f"{APP_NAME} — {self.project.project_name}")
        self._refresh_project_plugin_notice()

    def _request_document_replacement(self, action: str, proceed, *, on_abort=None, before_save=None) -> bool:
        self.project_notes.flush()
        if not self.document.dirty:
            proceed()
            return True
        before = self.document.revision
        choice = QMessageBox.question(
            self,
            i18n.tr("Unsaved project"),
            i18n.tr(f"Save changes before you {action}?"),
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save,
        )
        if choice == QMessageBox.StandardButton.Discard:
            if before != self.document.revision:
                return False
            proceed()
            return True
        if choice == QMessageBox.StandardButton.Save:
            self._cancel_folder_import(announce=False)
            return self.request_save_project(after_save=proceed, on_abort=on_abort, before_save=before_save)
        return False

    def _prepare_project_close(self) -> bool:
        self.project_notes.flush()
        if self._project_file_operation == "Save":
            self._project_file_busy()
            return False
        self._cancel_project_open()
        def ask(title, question):
            button = QMessageBox.StandardButton
            choice = QMessageBox.question(self, i18n.tr(title), i18n.tr(question),
                                          button.Save | button.Discard | button.Cancel, button.Save)
            return {button.Save: True, button.Discard: False}.get(choice)

        def saved():
            if self._project_close.saved(self.document.needs_save_on_close):
                QTimer.singleShot(0, self.close)

        if not self._project_close.request(
            needs_save=self.isVisible() and self.document.needs_save_on_close,
            revision=lambda: (id(self.document.state), self.document.revision), ask=ask,
            save=lambda: self.request_save_project(after_save=saved, on_abort=self._project_close.abort),
        ):
            return False
        return all(handle.wait() for handle in list(self._project_file_jobs))
