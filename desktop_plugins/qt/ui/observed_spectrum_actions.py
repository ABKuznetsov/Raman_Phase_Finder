from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QFileDialog

from vibrational_finder.interface_model.language import tr
from vibrational_finder.io.xy_loader import supported_spectrum_extensions
from vibrational_finder.plugin_api.data import IMPORTER_SLOT
from vibrational_finder.plugin_host.data_formats import PluginDataFormat, list_data_formats
from vibrational_finder.project_import_commands import (
    PreparedProjectImport, ProjectImportResult, apply_project_import, import_project_spectra, prepare_project_import,
)
from vibrational_finder.ui.background_task import BackgroundTaskHandle
from vibrational_finder.ui.workspace_preferences import (
    LAST_IMPORT_DIRECTORY_KEY,
    LAST_PROJECT_DIRECTORY_KEY,
    LAST_PROJECT_SAVE_DIRECTORY_KEY,
)


_IMPORTING_SPECTRA = "Importing spectra… (Esc to cancel)"


class ObservedSpectrumActionsMixin:
    """Batch import actions shared by the modular spectroscopy window."""

    last_import_failures: list[str]

    def _init_spectrum_import_actions(self) -> None:
        self._folder_import_job: BackgroundTaskHandle | None = None
        self._folder_import_worker: BackgroundTaskHandle | None = None
        self._close_after_folder_import = False
        self._folder_import_escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._folder_import_escape.setEnabled(False)
        self.setAcceptDrops(True)
        self._spectrum_drop_targets = set()
        for target in (
            self.plot_host, self.plot_canvas, self.spectrum_plot, self.spectrum_plot.viewport(),
            self.project_tree, self.project_tree.viewport(),
        ):
            self._register_spectrum_drop_target(target)

    def _register_spectrum_drop_target(self, widget) -> None:
        widget.setAcceptDrops(True)
        widget.installEventFilter(self)
        self._spectrum_drop_targets.add(widget)
        widget.destroyed.connect(lambda _object=None, target=widget: self._spectrum_drop_targets.discard(target))

    def manage_instruments(self):
        from .instruments import InstrumentDialog
        dialog = InstrumentDialog(self)
        dialog.exec()
        dialog.deleteLater()

    def request_import_data(self) -> None:
        patterns = " ".join(f"*{suffix}" for suffix in supported_spectrum_extensions())
        choices = {format.file_filter: format for format in list_data_formats(IMPORTER_SLOT)}
        filters = ";;".join((tr("Spectra") + f" ({patterns})", *choices, tr("All files") + " (*)"))
        files, selected = QFileDialog.getOpenFileNames(
            self, tr("Import Raman spectra"), self._last_import_directory(),
            filters,
        )
        if files:
            paths = [Path(path) for path in files]
            self._start_folder_import(paths, plugin_format=choices.get(selected))

    def request_import_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self, tr("Import folder as spectra"), self._last_import_directory(),
        )
        if folder:
            self._start_folder_import([Path(folder)])

    def _last_import_directory(self) -> str:
        return self.workspace_preferences.last_directory(
            LAST_IMPORT_DIRECTORY_KEY, LAST_PROJECT_DIRECTORY_KEY, LAST_PROJECT_SAVE_DIRECTORY_KEY,
        )

    @staticmethod
    def _spectral_drop_paths(event) -> list[Path]:
        suffixes = set(supported_spectrum_extensions())
        paths = []
        for url in event.mimeData().urls():
            if url.isLocalFile():
                path = Path(url.toLocalFile())
                try:
                    supported = path.is_dir() or (path.is_file() and path.suffix.lower() in suffixes)
                except OSError:
                    # Let the import batch report why this dropped path cannot be read.
                    supported = True
                if supported:
                    paths.append(path)
        return paths

    def _handle_spectrum_drop(self, event) -> bool:
        paths = self._spectral_drop_paths(event)
        if not paths or not (event.possibleActions() & Qt.DropAction.CopyAction):
            return False
        # Import never moves or removes the files selected in Finder.
        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()
        if event.type() == QEvent.Type.Drop:
            self._start_folder_import(paths)
        return True

    def dragEnterEvent(self, event) -> None:
        if not self._handle_spectrum_drop(event):
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if not self._handle_spectrum_drop(event):
            super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:
        if not self._handle_spectrum_drop(event):
            super().dropEvent(event)

    def eventFilter(self, watched, event) -> bool:
        if (event.type() in {QEvent.Type.DragEnter, QEvent.Type.DragMove, QEvent.Type.Drop}
                and watched in getattr(self, "_spectrum_drop_targets", ()) and self._handle_spectrum_drop(event)):
            return True
        return super().eventFilter(watched, event)

    def import_spectrum_paths(self, paths: Sequence[Path]) -> list[str]:
        return self._import_data_paths(paths)

    def import_folder_paths(self, paths: Sequence[Path]) -> list[str]:
        return self._import_data_paths(paths)

    def _import_data_paths(self, paths: Sequence[Path]) -> list[str]:
        return self._report_import_result(import_project_spectra(self.document, paths))

    def _start_folder_import(
        self, paths: Sequence[Path], *, plugin_format: PluginDataFormat | None = None,
    ) -> None:
        if self._project_file_busy():
            return
        if self._folder_import_worker is not None:
            self.statusBar().showMessage(tr("Another spectrum import is still running."), 4000)
            return

        from .instruments import import_settings
        document, generation = self.document, self.document._generation
        metadata = import_settings(self)
        if (metadata is None or self.document is not document or document._generation is not generation
                or self._project_file_busy() or self._folder_import_worker is not None):
            return
        selected = tuple(path.absolute() for path in paths)
        def prepare() -> PreparedProjectImport:
            if plugin_format is None:
                return prepare_project_import(selected)
            # Explicitly selected files only; a plugin picker never imports a folder's contents.
            return prepare_project_import(selected, parser=plugin_format.read, supported_extensions=tuple)

        handle = BackgroundTaskHandle(prepare, self)
        self._folder_import_job = self._folder_import_worker = handle
        self._folder_import_escape.setEnabled(True)
        self._import_status_message = tr(_IMPORTING_SPECTRA)
        self.statusBar().showMessage(self._import_status_message)

        def finish(prepared: PreparedProjectImport | None, *, error: str = "") -> None:
            if self._folder_import_job is not handle:
                return
            self._clear_folder_import_job()
            if self.document is not document or document._generation is not generation:
                return
            if prepared is not None and plugin_format is not None:
                try:
                    plugin_format.require_active()
                except ValueError as exc:
                    prepared, error = None, str(exc)
            result = (apply_project_import(document, prepared, metadata=metadata) if prepared is not None
                      else ProjectImportResult((), (error,), None))
            self._report_import_result(result)

        def drained() -> None:
            self._folder_import_worker = None
            if self._folder_import_job is handle:
                self._clear_folder_import_job()
            if self._close_after_folder_import:
                QTimer.singleShot(0, self, self._resume_close_after_folder_import)

        handle.finished.connect(finish)
        handle.failed.connect(lambda error, _details: finish(None, error=error or "Could not read the selected spectra."))
        handle.drained.connect(drained)
        self._background_lane.submit(handle)

    def _clear_folder_import_job(self) -> None:
        self._folder_import_job = None
        self._folder_import_escape.setEnabled(False)
        if self.statusBar().currentMessage() == self._import_status_message:
            self.statusBar().clearMessage()

    def _cancel_folder_import(self, *, announce: bool = True) -> None:
        handle = self._folder_import_job
        if handle is None:
            return
        self._clear_folder_import_job()
        self._background_lane.cancel(handle)
        if announce:
            self.statusBar().showMessage(tr("Import cancelled; no spectra were added."), 7000)

    def _defer_close_for_folder_import(self) -> bool:
        if self._close_after_folder_import:
            return True
        if self._folder_import_worker is None:
            return False
        # A queued job may drain synchronously during cancellation.
        self._close_after_folder_import = True
        self._cancel_folder_import(announce=False)
        self.statusBar().showMessage(tr("Stopping spectrum import before closing…"))
        return True

    def _resume_close_after_folder_import(self) -> None:
        self._close_after_folder_import = False
        self.statusBar().clearMessage()
        self.close()

    def _report_import_result(self, result: ProjectImportResult) -> list[str]:
        imported = list(result.imported_ids)
        self.last_import_failures = list(result.failures)
        if result.first_directory is not None:
            self.workspace_preferences.remember_directory(LAST_IMPORT_DIRECTORY_KEY, result.first_directory)
        if imported:
            self._refresh_project_tree()
            self.set_active_spectrum(self.project.active_spectrum_key)
        summary = tr("Imported {n} spectrum" if len(imported) == 1 else "Imported {n} spectrums").replace("{n}", str(len(imported)))
        if self.last_import_failures:
            summary += tr("; {n} failed").replace("{n}", str(len(self.last_import_failures)))
            summary += f" — {self.last_import_failures[0]}"
        elif result.warnings:
            summary += f" — {result.warnings[0]}"
        self.statusBar().showMessage(summary, 7000)
        return imported

