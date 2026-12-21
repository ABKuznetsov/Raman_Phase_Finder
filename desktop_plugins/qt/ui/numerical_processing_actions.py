"""Window orchestration for detached smoothing and measured-band previews."""
from __future__ import annotations

from dataclasses import asdict, replace

from vibrational_finder.models import ObservedSpectrum
from vibrational_finder.plugin_api.background import MethodRef
from vibrational_finder.plugin_api.common import Parameters, freeze_parameters
from vibrational_finder.plugin_api.processing import (
    BAND_DETECTION_SLOT, SMOOTHING_SLOT, BandDetectionResult, SmoothingResult,
)
from vibrational_finder.plugin_host.background_history import background_input_digest, spectrum_view_for_background
from vibrational_finder.plugin_host.numerical_methods import NATIVE_BAND_DETECTOR, native_smoothing_method
from vibrational_finder.plugin_host.smoothing_history import MaterializedSmoothing
from vibrational_finder.processing_state import MATERIALIZED_SMOOTHING_OPERATION, ProcessingOperation
from vibrational_finder.ui.analysis_job_controller import AnalysisJobController
from vibrational_finder.ui.band_workspace import BandWorkspace
from vibrational_finder.ui.numerical_processing_work import (
    NumericalPreviewOutcome, NumericalPreviewRequest, NumericalPreviewWork, as_project_bands,
)
from vibrational_finder.ui.preprocessing_panels import SmoothPanel
from vibrational_finder.ui.vibrational_plot import show_observed_spectrum


_STALE = "The preview became stale. Preview the current settings again."


class NumericalProcessingActionsMixin:
    """Preview on the shared worker lane; only the window can commit."""

    def _init_numerical_processing(self) -> None:
        self._numerical_preview_request: NumericalPreviewRequest | None = None
        self._numerical_preview_panel: SmoothPanel | BandWorkspace | None = None
        self._numerical_preview_result: MaterializedSmoothing | BandDetectionResult | None = None
        self.numerical_processing_job_controller = AnalysisJobController(
            NumericalPreviewWork(self._show_numerical_preview), self, lane=self._background_lane,
        )
        self.numerical_processing_job_controller.failed_for_request.connect(self._numerical_preview_failed)

    def _clear_numerical_preview(self) -> None:
        self._numerical_preview_request = None
        self._numerical_preview_panel = None
        self._numerical_preview_result = None
        self.numerical_processing_job_controller.cancel()

    def _numerical_choice(
        self, panel: SmoothPanel | BandWorkspace,
    ) -> tuple[str, MethodRef, Parameters, bool]:
        slot = SMOOTHING_SLOT if isinstance(panel, SmoothPanel) else BAND_DETECTION_SLOT
        spec = panel.external_method()
        if spec is not None:
            if spec.slot != slot:
                raise ValueError("The chosen method does not provide this type of processing.")
            return slot, spec.method, panel.external_parameters(spec.method), True
        if isinstance(panel, SmoothPanel):
            operation = self._operation_from_panel()
            if operation is None or operation.kind != "smooth":
                raise ValueError("Choose a smoothing method.")
            return slot, native_smoothing_method(panel.method()), freeze_parameters(operation.parameters), False
        return slot, NATIVE_BAND_DETECTOR, asdict(panel.options()), False

    def _set_numerical_status(
        self, panel: SmoothPanel | BandWorkspace, message: str, *, can_apply: bool = False, error: bool = False,
    ) -> None:
        if isinstance(panel, SmoothPanel):
            panel.set_preview_status(message, can_apply=can_apply)
        else:
            panel.set_preview(message, can_apply=can_apply, error=error)

    def _start_numerical_preview(self, spectrum: ObservedSpectrum, panel: SmoothPanel | BandWorkspace) -> None:
        self._clear_numerical_preview()
        if panel is not self._active_processing_panel:
            return
        smoothing = isinstance(panel, SmoothPanel)
        if smoothing:
            self._processing_preview_operation = None
            self._draw_smoothing_spectrum(spectrum, preserve_x_range=True)
        self._set_numerical_status(panel, "Calculating smoothing preview…" if smoothing else "Detecting bands…")
        try:
            if isinstance(panel, BandWorkspace) and panel.current_spectrum_id != spectrum.id:
                raise ValueError("The active spectrum changed.")
            slot, method, parameters, external = self._numerical_choice(panel)
            view = spectrum_view_for_background(spectrum)
            request = NumericalPreviewRequest(
                generation=self.document._generation,
                spectrum_id=spectrum.id,
                processing_revision=self._processing_revision(spectrum.id),
                input_digest=background_input_digest(view),
                spectrum=view,
                kind=spectrum.kind,
                slot=slot,
                method=method,
                parameters=freeze_parameters(parameters),
                releases=self._ensure_background_releases() if external else None,
                document_revision=None if smoothing else self.document.revision,
            )
        except (OSError, ValueError) as exc:
            self._set_numerical_status(panel, str(exc), error=True)
            return
        self._numerical_preview_panel = panel
        self._numerical_preview_request = request
        self.numerical_processing_job_controller.start(request)

    def _numerical_preview_is_current(self, request: NumericalPreviewRequest) -> bool:
        spectrum = self.active_spectrum()
        panel = self._numerical_preview_panel
        if (
            request is not self._numerical_preview_request or panel is None or panel is not self._active_processing_panel
            or spectrum is None or spectrum.id != request.spectrum_id or spectrum.kind is not request.kind
            or self.document._generation is not request.generation
            or self._processing_revision(spectrum.id) != request.processing_revision
            or (request.document_revision is not None and request.document_revision != self.document.revision)
            or (isinstance(panel, BandWorkspace) and panel.current_spectrum_id != spectrum.id)
        ):
            return False
        try:
            slot, method, parameters, external = self._numerical_choice(panel)
            if (slot != request.slot or method != request.method or parameters != request.parameters
                    or external != (request.releases is not None)):
                return False
            if request.releases is not None and request.releases.resolve(method).spec.slot != slot:
                return False
            return background_input_digest(spectrum_view_for_background(spectrum)) == request.input_digest
        except (OSError, ValueError, RecursionError):
            return False

    def _show_numerical_preview(self, outcome: NumericalPreviewOutcome) -> bool:
        request, result = outcome.request, outcome.result
        panel = self._numerical_preview_panel
        if request is not self._numerical_preview_request or panel is None:
            return False
        if not self._numerical_preview_is_current(request):
            self._numerical_preview_failed(request, _STALE, "")
            return False
        try:
            if isinstance(panel, SmoothPanel) and isinstance(result, SmoothingResult):
                saved = MaterializedSmoothing(request.method, request.input_digest, request.parameters, request.spectrum, result)
                self._numerical_preview_result = saved
                self._draw_smoothing_spectrum(self.active_spectrum(), saved, preserve_x_range=True)
                message, warnings = "Preview ready", saved.result.warnings
            elif isinstance(panel, BandWorkspace) and isinstance(result, BandDetectionResult):
                self._numerical_preview_result = result
                message = (f"Preview: {len(result.bands)} measured bands" if result.bands
                           else "No bands found. Apply to clear the current measured bands.")
                warnings = result.warnings
            else:
                raise ValueError("The preview returned the wrong type of result.")
        except ValueError as exc:
            self._numerical_preview_failed(request, str(exc), "")
            return False
        self._set_numerical_status(panel, " · ".join((message, *warnings)), can_apply=True)
        return True

    def _numerical_preview_failed(
        self, request: NumericalPreviewRequest, message: str, _details: str, *, redraw: bool = True,
    ) -> None:
        if request is not self._numerical_preview_request:
            return
        panel = self._numerical_preview_panel
        self._clear_numerical_preview()
        if panel is not None and panel is self._active_processing_panel:
            self._set_numerical_status(panel, message or "The preview failed.", error=True)
            if redraw and isinstance(panel, SmoothPanel):
                self._draw_smoothing_spectrum(self.active_spectrum(), preserve_x_range=True)

    def _commit_numerical_preview(self, spectrum: ObservedSpectrum) -> None:
        request, result, panel = (
            self._numerical_preview_request, self._numerical_preview_result, self._numerical_preview_panel,
        )
        if request is None or result is None or panel is None:
            return
        if spectrum is not self.active_spectrum() or not self._numerical_preview_is_current(request):
            self._numerical_preview_failed(request, _STALE, "")
            return
        try:
            if isinstance(result, BandDetectionResult) and isinstance(panel, BandWorkspace):
                panel.store_detected(spectrum.id, as_project_bands(result, request.method))
                self._clear_numerical_preview()
                self._set_numerical_status(panel, " · ".join((f"Applied {len(result.bands)} measured bands", *result.warnings)))
                return
            if not isinstance(result, MaterializedSmoothing):
                raise ValueError("No current smoothing preview to apply.")
            preview_range = self.spectrum_plot.viewRange()
            operation = ProcessingOperation(MATERIALIZED_SMOOTHING_OPERATION, materialized_smoothing=result)
            self.processing_controller.commit_materialized_smoothing(
                spectrum.id, operation, expected_processing_revision=request.processing_revision,
                expected_input_digest=request.input_digest,
            )
        except ValueError as exc:
            self._numerical_preview_failed(request, str(exc), "")
            return
        self._clear_processing_editor()
        self.set_active_spectrum(spectrum.id)
        self._restore_processing_view(preview_range)
        if request.releases is not None:
            self._refresh_processing_plugin_notices()
        if result.result.warnings:
            self.statusBar().showMessage(" · ".join(result.result.warnings), 7000)

    def _draw_smoothing_spectrum(
        self, spectrum: ObservedSpectrum | None, result: MaterializedSmoothing | None = None, *,
        preserve_view: bool = False, preserve_x_range: bool = False,
    ) -> None:
        if result is not None and spectrum is not None:
            spectrum = replace(spectrum, y=list(result.result.y))
        show_observed_spectrum(
            self.spectrum_plot, spectrum, preview=result is not None,
            preserve_view=preserve_view, preserve_x_range=preserve_x_range,
        )
        self._apply_plot_appearance(spectrum=spectrum)
        if result is None and hasattr(self, "_restore_plugin_layers_on_native_draw"):
            self._restore_plugin_layers_on_native_draw()

    def _redraw_smoothing_preview(self, preserve_view: bool = False, preserve_x_range: bool = False) -> bool:
        result = getattr(self, "_numerical_preview_result", None)
        if not isinstance(result, MaterializedSmoothing):
            return False
        request = self._numerical_preview_request
        if request is None:
            return False
        if not self._numerical_preview_is_current(request):
            self._numerical_preview_failed(request, _STALE, "", redraw=False)
            return False
        self._draw_smoothing_spectrum(
            self.active_spectrum(), result, preserve_view=preserve_view, preserve_x_range=preserve_x_range,
        )
        return True
