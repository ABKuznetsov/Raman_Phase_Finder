from __future__ import annotations

from contextlib import contextmanager

from os.path import lexists
from pathlib import Path

from PySide6.QtWidgets import QDialog, QFileDialog, QInputDialog, QMessageBox

from vibrational_finder.interface_model.language import tr
from vibrational_finder.plot_export.options import FORMAT_FILTERS, PlotExportFormat, figure_destination
from vibrational_finder.plot_export.preferences import EXPORT_DEFAULT, read_publication_preferences, save_publication_preferences
from vibrational_finder.plot_export.snapshot import freeze_canvas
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


@contextmanager
def _export_axis_labels(plot, settings):
    from vibrational_finder.plot_export.preferences import export_caption, label_language
    language = label_language()
    restore = []
    try:
        if language != "plot":
            for side in ("bottom", "left", "top", "right"):
                axis = plot.getAxis(side)
                if getattr(settings, f"{side}_axis_label") or not axis.label.isVisible():
                    continue
                text = export_caption(axis.labelText, language)
                if text != axis.labelText:
                    restore.append((axis.label, axis.label.toHtml()))
                    axis.label.setHtml(axis.labelString().replace(axis.labelText, text, 1))
        yield
    finally:
        for label, html in restore:
            label.setHtml(html)


class PublicationExportActionsMixin:
    def _init_publication_export_actions(self) -> None:
        self.publication_export_controller = PublicationExportController()
        self._plugin_data_export_job: BackgroundTaskHandle | None = None

    def _choose_publication_export_path(self, format: PlotExportFormat, directory: str = "") -> Path | None:
        label, suffixes = FORMAT_FILTERS[format]
        globs = " ".join(f"*{suffix}" for suffix in suffixes)
        directory = directory or self.workspace_preferences.last_directory(
            LAST_EXPORT_DIRECTORY_KEY, LAST_PROJECT_DIRECTORY_KEY, LAST_PROJECT_SAVE_DIRECTORY_KEY,
            LAST_IMPORT_DIRECTORY_KEY,
        )
        path, _selected = QFileDialog.getSaveFileName(
            self,
            tr("Export publication figure"),
            str(Path(directory) / f"ir_raman_figure{suffixes[0]}"),
            f"{tr(label)} ({globs})",
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if not path:
            return None
        return figure_destination(path, format)

    def request_publication_export(self) -> None:
        initial, directory = read_publication_preferences()
        dialog = PlotExportDialog(
            self.spectrum_plot.size(),
            initial or EXPORT_DEFAULT,
            self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        options = dialog.options()
        destination = self._choose_publication_export_path(options.format, directory)
        if destination is None:
            return
        overwrite = lexists(destination)
        if overwrite and QMessageBox.question(
            self, tr("Export publication figure"), tr("Replace {name}?").format(name=destination.name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            with _export_axis_labels(self.spectrum_plot, self._plot_settings_model()), freeze_canvas(self.spectrum_plot) as figure:
                self.publication_export_controller.export(figure, options, destination, overwrite=overwrite)
        except Exception as exc:
            QMessageBox.warning(self, tr("Export publication figure"), tr(str(exc)))
            return
        try:
            save_publication_preferences(options, destination.parent)
        except OSError:
            pass
        self.workspace_preferences.remember_directory(LAST_EXPORT_DIRECTORY_KEY, destination.parent)
        self.statusBar().showMessage(tr("Exported publication figure: {path}").format(path=destination), 6000)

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

