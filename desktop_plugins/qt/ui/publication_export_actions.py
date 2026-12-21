from __future__ import annotations

from os.path import lexists
from pathlib import Path

from PySide6.QtWidgets import QDialog, QFileDialog, QInputDialog, QMessageBox

from vibrational_finder.interface_model.language import tr
from vibrational_finder.plot_export.options import PlotExportFormat, PlotExportOptions
from vibrational_finder.plugin_api.data import EXPORT_FORMAT_SLOT
from vibrational_finder.plugin_host.data_formats import list_data_formats, snapshot_for_export
from vibrational_finder.publication_export_controller import PublicationExportController
from vibrational_finder.ui.background_task import BackgroundTaskHandle
from vibrational_finder.ui.plot_export_dialog import PlotExportDialog
from vibrational_finder.ui.workspace_preferences import (
    LAST_EXPORT_DIRECTORY_KEY,
    LAST_IMPORT_DIRECTORY_KEY,
    LAST_PROJECT_DIRECTORY_KEY,
    LAST_PROJECT_SAVE_DIRECTORY_KEY,
)


_FORMAT_DETAILS = {
    PlotExportFormat.SVG: ("svg", "Layered SVG (*.svg)"),
    PlotExportFormat.PDF: ("pdf", "Vector PDF (*.pdf)"),
    PlotExportFormat.PNG: ("png", "PNG image (*.png)"),
    PlotExportFormat.JPG: ("jpg", "JPEG image (*.jpg *.jpeg)"),
}


class PublicationExportActionsMixin:
    def _init_publication_export_actions(self) -> None:
        self.publication_export_controller = PublicationExportController()
        self._last_publication_export_options: PlotExportOptions | None = None
        self._plugin_data_export_job: BackgroundTaskHandle | None = None

    def _choose_publication_export_path(self, format: PlotExportFormat) -> Path | None:
        suffix, file_filter = _FORMAT_DETAILS[format]
        directory = self.workspace_preferences.last_directory(
            LAST_EXPORT_DIRECTORY_KEY, LAST_PROJECT_DIRECTORY_KEY, LAST_PROJECT_SAVE_DIRECTORY_KEY,
            LAST_IMPORT_DIRECTORY_KEY,
        )
        path, _selected = QFileDialog.getSaveFileName(
            self,
            "Export publication figure",
            str(Path(directory) / f"ir_raman_figure.{suffix}"),
            file_filter,
        )
        if not path:
            return None
        allowed = (".jpg", ".jpeg") if format is PlotExportFormat.JPG else (f".{suffix}",)
        if not path.lower().endswith(allowed):
            path += f".{suffix}"
        return Path(path)

    def request_publication_export(self) -> None:
        dialog = PlotExportDialog(
            self.spectrum_plot.size(),
            self._last_publication_export_options,
            self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        options = dialog.options()
        destination = self._choose_publication_export_path(options.format)
        if destination is None:
            return
        try:
            self.publication_export_controller.export(self.spectrum_plot, options, destination)
        except Exception as exc:
            QMessageBox.warning(self, "Export publication figure", f"Could not export the current plot:\n{exc}")
            return
        self._last_publication_export_options = options
        self.workspace_preferences.remember_directory(LAST_EXPORT_DIRECTORY_KEY, destination.parent)
        self.statusBar().showMessage(f"Exported publication figure: {destination}", 6000)

    def request_plugin_data_export(self) -> None:
        if self.plugin_data_export_busy():
            self.statusBar().showMessage(tr("A spectrum export is already running."), 5000)
            return
        spectrum = self.active_spectrum()
        if spectrum is None:
            self.statusBar().showMessage(tr("Select a spectrum to export."), 5000)
            return
        choices = {format.file_filter: format for format in list_data_formats(EXPORT_FORMAT_SLOT)}
        if not choices:
            self.statusBar().showMessage(tr("No active spectrum export plugin is available."), 5000)
            return
        title = "Export spectrum with plugin"
        selected, accepted = QInputDialog.getItem(self, title, "Format:", list(choices), editable=False)
        if not accepted or selected not in choices:
            return
        format = choices[selected]
        try:
            snapshot = snapshot_for_export(
                spectrum, self.document.revision,
                metadata=self.project.sample_metadata.get(spectrum.id, {}),
                bands=self.project.sample_bands.get(spectrum.id, ()),
            )
        except ValueError as exc:
            QMessageBox.warning(self, title, f"Could not prepare the selected spectrum:\n{exc}")
            return
        directory = self.workspace_preferences.last_directory(
            LAST_EXPORT_DIRECTORY_KEY, LAST_PROJECT_DIRECTORY_KEY, LAST_PROJECT_SAVE_DIRECTORY_KEY,
            LAST_IMPORT_DIRECTORY_KEY,
        )
        dialog = QFileDialog(self, title, directory, format.file_filter)
        dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
        dialog.setDefaultSuffix(format.suffix.lstrip("."))
        dialog.setOption(QFileDialog.Option.DontConfirmOverwrite, True)
        dialog.selectFile(f"spectrum{format.suffix}")
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        destination = Path(dialog.selectedFiles()[0])
        if destination.suffix.casefold() != format.suffix:
            QMessageBox.warning(self, title, f"Choose a filename ending in {format.suffix}.")
            return
        overwrite = lexists(destination)
        if overwrite and QMessageBox.question(
            self, title, f"Replace {destination.name}?",
        ) != QMessageBox.StandardButton.Yes:
            return

        message = "Exporting selected spectrum…"
        self.statusBar().showMessage(message)
        handle = BackgroundTaskHandle(lambda: format.write(destination, snapshot, overwrite=overwrite), self)
        self._plugin_data_export_job = handle

        def finish(warnings: tuple[str, ...]) -> None:
            self.workspace_preferences.remember_directory(LAST_EXPORT_DIRECTORY_KEY, destination.parent)
            detail = f" — {warnings[0]}" if warnings else ""
            self.statusBar().showMessage(f"Exported spectrum: {destination}{detail}", 7000)

        def drained() -> None:
            self._plugin_data_export_job = None
            if self.statusBar().currentMessage() == message:
                self.statusBar().clearMessage()

        handle.finished.connect(finish)
        handle.failed.connect(
            lambda error, _details: QMessageBox.warning(self, title, f"Could not export the selected spectrum:\n{error}")
        )
        handle.drained.connect(drained)
        self._background_lane.submit(handle)

    def plugin_data_export_busy(self) -> bool:
        return self._plugin_data_export_job is not None

