"""Explicit, read-only runs of scientific plugin providers in the Finder desktop."""

from __future__ import annotations

from dataclasses import dataclass, field

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QInputDialog

from vibrational_finder.interface_model.language import tr
from vibrational_finder.cancellation import JobCancelled, checkpoint, current_cancel_event
from vibrational_finder.models import ObservedSpectrum
from vibrational_finder.plugin_api.analysis import (
    DECONVOLUTION_SLOT, GAIN_SLOT, QUANTIFICATION_SLOT,
    DeconvolutionRequest, DeconvolutionResult, GainRequest, GainResult, QuantificationRequest, QuantificationResult,
)
from vibrational_finder.plugin_api.common import Parameters, freeze_parameters
from vibrational_finder.plugin_host.analysis_dispatch import AnalysisDispatcher, AnalysisMethod
from vibrational_finder.plugin_host.project_analysis_inputs import ProjectAnalysisInput, capture_project_analysis
from vibrational_finder.plugins import RegisteredContribution
from vibrational_finder.project_document import ProjectDocument
from vibrational_finder.ui.analysis_job_controller import AnalysisJobController
from vibrational_finder.ui.plugin_panel_view import ask_plugin_parameters


_SL_META = {
    GAIN_SLOT: "Gain",
    DECONVOLUTION_SLOT: "Deconvolution",
    QUANTIFICATION_SLOT: "Quantification",
}


@dataclass(frozen=True, slots=True)
class _Selection:
    document: ProjectDocument = field(repr=False, compare=False)
    generation: object = field(repr=False)
    revision: int
    spectrum: ObservedSpectrum = field(repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class _PreviewRun:
    selection: _Selection
    method: AnalysisMethod
    release: RegisteredContribution
    inputs: ProjectAnalysisInput
    parameters: Parameters


@dataclass(frozen=True, slots=True)
class _PreviewOutcome:
    run: _PreviewRun
    request: GainRequest | DeconvolutionRequest | QuantificationRequest
    result: GainResult | DeconvolutionResult | QuantificationResult


class _PreviewWork:
    def __init__(self, dispatcher: AnalysisDispatcher, apply) -> None:
        self.dispatcher = dispatcher
        self.apply_if_current = apply

    def run(self, run: _PreviewRun) -> _PreviewOutcome:
        checkpoint()
        if self.dispatcher.require_current(run.method, for_desktop=True) is not run.release:
            raise ValueError("The chosen plugin release is no longer active.")
        try:
            request = run.inputs.request(run.parameters)
            checkpoint()
            if self.dispatcher.require_current(run.method, for_desktop=True) is not run.release:
                raise ValueError("The chosen plugin release changed while preparing inputs.")
            result = self.dispatcher.run(run.method, request, for_desktop=True)
        except JobCancelled as exc:
            event = current_cancel_event.get()
            if event is not None and event.is_set():
                raise
            raise ValueError("The plugin cancelled its analysis.") from exc
        checkpoint()
        return _PreviewOutcome(run, request, result)


class PluginAnalysisPreviewMixin:
    def _init_plugin_analysis_preview(self) -> None:
        self._analysis_preview_dispatcher = AnalysisDispatcher()
        self._analysis_preview_job: AnalysisJobController | None = None
        self._analysis_preview_run: _PreviewRun | None = None
        self._analysis_preview_result = None
        self._analysis_result_run: _PreviewRun | None = None

    def _plugin_analysis_choices(self) -> dict[str, AnalysisMethod]:
        choices = {}
        for slot, title in _SL_META.items():
            for method in self._analysis_preview_dispatcher.available(slot, for_desktop=True):
                ref = method.method
                label = f"{title} — {method.label} [{ref.plugin_id} / {ref.contribution_id} · {ref.version}]"
                choices[label] = method
        return choices

    def _plugin_analysis_menu_state(self, *, have_methods: bool | None = None) -> None:
        from vibrational_finder.ui.finder_menu import set_plugin_analysis_actions

        if have_methods is None:
            have_methods = bool(self._plugin_analysis_choices())
        job = self._analysis_preview_job
        set_plugin_analysis_actions(self, available=have_methods, running=job is not None and job.is_running())

    def _selection_is_current(self, selection: _Selection) -> bool:
        return (self.document is selection.document and self.document._generation is selection.generation
                and self.document.revision == selection.revision and self.active_spectrum() is selection.spectrum)

    def _preview_is_current(self, run: _PreviewRun) -> bool:
        if not self._selection_is_current(run.selection):
            return False
        try:
            current = self._analysis_preview_dispatcher.require_current(run.method, for_desktop=True)
        except (OSError, ValueError, RecursionError):
            return False
        return current is run.release

    def _choose_plugin_analysis(self) -> None:
        if self._analysis_preview_job is not None and self._analysis_preview_job.is_running():
            return
        spectrum = self.active_spectrum()
        if spectrum is None:
            self.statusBar().showMessage(tr("Select a spectrum to run a plugin analysis."), 5000)
            return
        selection = _Selection(self.document, self.document._generation, self.document.revision, spectrum)
        choices = self._plugin_analysis_choices()
        if not choices:
            self._plugin_analysis_menu_state(have_methods=False)
            return
        name, accepted = QInputDialog.getItem(self, "Plugin analysis preview", "Method:", list(choices), editable=False)
        if not accepted or name not in choices:
            return
        if not self._selection_is_current(selection):
            self.statusBar().showMessage(tr("The selected spectrum changed. Start the plugin analysis again."), 5000)
            return
        method = choices[name]
        try:
            release = self._analysis_preview_dispatcher.require_current(method, for_desktop=True)
            inputs = capture_project_analysis(self.document, method.slot)
        except (OSError, ValueError, RecursionError) as exc:
            self.statusBar().showMessage(str(exc), 8000)
            return

        note = f"{spectrum.name or 'Selected spectrum'}\n\n{inputs.description}\n\n" \
               "This preview does not accept or remove phases, change the spectrum, or replace the standard method."
        parameters = ask_plugin_parameters(
            self, f"Preview — {_SL_META[method.slot]}: {method.label}", method.parameters, note=note,
        )
        if parameters is None:
            return
        run = _PreviewRun(selection, method, release, inputs, freeze_parameters(parameters))
        if not self._preview_is_current(run):
            self.statusBar().showMessage(tr("The project or the selected plugin changed. Start the analysis again."), 6000)
            return

        if self._analysis_preview_job is None:
            job = self._analysis_preview_job = AnalysisJobController(
                _PreviewWork(self._analysis_preview_dispatcher, self._show_plugin_analysis_result),
                self, lane=self._background_lane,
            )
            job.failed.connect(lambda message, _details: self.statusBar().showMessage(message, 8000))
            job.stale.connect(lambda _outcome: self.statusBar().showMessage(
                tr("The plugin analysis is no longer current. Its result was not shown."), 6000,
            ))
            job.cancelled.connect(lambda: self.statusBar().showMessage(tr("Plugin analysis cancelled."), 3500))
            job.runningChanged.connect(self._analysis_preview_running_changed)
        self._analysis_preview_run = run
        self.statusBar().showMessage(f"Preparing inputs and running {method.label}…")
        self._analysis_preview_job.start(run)

    def _analysis_preview_running_changed(self, running: bool) -> None:
        if not running:
            self._analysis_preview_run = None
        self._plugin_analysis_menu_state()

    def _show_plugin_analysis_result(self, outcome: _PreviewOutcome) -> bool:
        if not self._preview_is_current(outcome.run):
            return False
        from vibrational_finder.ui.plugin_analysis_result_dialog import PluginAnalysisResultDialog

        self._close_plugin_analysis_result()
        try:
            dialog = PluginAnalysisResultDialog(outcome.result, outcome.request, outcome.run.method, self)
        except (OSError, ValueError, TypeError, RecursionError) as exc:
            self.statusBar().showMessage(f"Could not display the analysis: {exc}", 8000)
            return True
        self._analysis_preview_result = dialog
        self._analysis_result_run = outcome.run
        dialog.setWindowTitle(f"{dialog.windowTitle()} — {outcome.run.selection.spectrum.name or 'Spectrum snapshot'}")
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        def closed(_code):
            if self._analysis_preview_result is dialog:
                self._analysis_preview_result = None
                self._analysis_result_run = None

        dialog.finished.connect(closed)
        dialog.show()
        self.statusBar().showMessage(tr("Plugin preview ready. Project unchanged."), 5000)
        return True

    def _close_plugin_analysis_result(self) -> None:
        dialog = self._analysis_preview_result
        self._analysis_preview_result = None
        self._analysis_result_run = None
        if dialog is not None:
            dialog.close()

    def _cancel_plugin_analysis(self) -> None:
        if self._analysis_preview_job is not None:
            self._analysis_preview_job.cancel()

    def _invalidate_plugin_analysis_selection(self) -> None:
        self._cancel_plugin_analysis()
        self._close_plugin_analysis_result()

    def _sync_plugin_analysis_selection(self) -> None:
        run = self._analysis_preview_run
        if run is not None and not self._selection_is_current(run.selection):
            self._cancel_plugin_analysis()
        shown = self._analysis_result_run
        if shown is not None and not self._selection_is_current(shown.selection):
            self._close_plugin_analysis_result()

    def _refresh_analysis_preview_permissions(self) -> None:
        run = self._analysis_preview_run
        if run is not None and not self._preview_is_current(run):
            self._cancel_plugin_analysis()
        shown = self._analysis_result_run
        if shown is not None and not self._preview_is_current(shown):
            self._close_plugin_analysis_result()
        self._plugin_analysis_menu_state()
