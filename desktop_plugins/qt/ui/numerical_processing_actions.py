"""Window orchestration for detached smoothing and measured-band previews."""
from __future__ import annotations

from dataclasses import replace

from vibrational_finder.models import ObservedSpectrum
from vibrational_finder.plugin_api.background import MethodRef
from vibrational_finder.plugin_api.common import Parameters
from vibrational_finder.plugin_api.processing import SmoothingResult
from vibrational_finder.plugin_host.background_history import background_input_digest, spectrum_view_for_background
from vibrational_finder.plugin_host.smoothing_history import MaterializedSmoothing
from vibrational_finder.ui.analysis_job_controller import AnalysisJobController
from vibrational_finder.ui.band_workspace import BandWorkspace
from vibrational_finder.services.band_detection_preview import (
    BandDetectionPreview, band_detection_choice, band_request_is_current, validate_band_request,
)
from vibrational_finder.services.numerical_processing_work import (
    builtin_method,
    NumericalPreviewOutcome, NumericalPreviewRequest, NumericalPreviewWork,
)
from vibrational_finder.ui.preprocessing_panels import SmoothPanel
from vibrational_finder.ui.vibrational_plot import show_observed_spectrum


_STALE = "The preview became stale. Preview the current settings again."


class NumericalProcessingActionsMixin:
    """Preview on the shared worker lane; only the window can commit."""

    def _init_numerical_processing(self) -> None:
        self._numerical_preview_request: NumericalPreviewRequest | None = None
        self._numerical_preview_panel: SmoothPanel | BandWorkspace | None = None
        self._numerical_preview_result: MaterializedSmoothing | BandDetectionPreview | None = None
        self.numerical_processing_job_controller = AnalysisJobController(
            NumericalPreviewWork(self._show_numerical_preview), self, lane=self._background_lane,
        )
        self.numerical_processing_job_controller.failed_for_request.connect(self._numerical_preview_failed)

    def _clear_numerical_preview(self) -> None:
        request = self._numerical_preview_request
        if request is not None and request.cursor is not None:
            request.cursor.reject(getattr(self, "_smoothing_operation", None))
        self._smoothing_operation = None
        self._numerical_preview_request = None
        self._numerical_preview_panel = None
        self._numerical_preview_result = None
        self.numerical_processing_job_controller.cancel()

    def _invalidate_numerical_preview(self) -> None:
        have_band_preview = isinstance(self._numerical_preview_result, BandDetectionPreview)
        self._clear_numerical_preview()
        if have_band_preview:
            self._redraw_active_spectrum(preserve_view=True)

    def _numerical_choice(
        self, panel: SmoothPanel | BandWorkspace,
    ) -> tuple[str, MethodRef, Parameters, bool]:
        slot = panel.controls.section.method_slot
        spec = panel.external_method()
        if spec is not None:
            if spec.slot != slot:
                raise ValueError("The chosen method does not provide this type of processing.")
            return slot, spec.method, panel.external_parameters(spec.method), True
        parameters = panel.controls.parameters()
        if isinstance(panel, BandWorkspace):
            method, parameters = band_detection_choice(self.active_spectrum().kind, parameters)
        else:
            method, parameters = builtin_method(slot, parameters)
        return slot, method, parameters, False

    def _set_numerical_status(
        self, panel: SmoothPanel | BandWorkspace, message: str, *, can_apply: bool = False, error: bool = False,
    ) -> None:
        if isinstance(panel, SmoothPanel):
            panel.set_preview_status(message, can_apply=can_apply)
        else:
            panel.set_preview(message, can_apply=can_apply, error=error)

    def _start_numerical_preview(self, spectrum: ObservedSpectrum, panel: SmoothPanel | BandWorkspace) -> None:
        self._invalidate_numerical_preview()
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
            request = NumericalPreviewRequest.snapshot(
                self.document, spectrum, slot, method, parameters,
                releases=self._ensure_background_releases() if external else None,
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
            if isinstance(panel, BandWorkspace):
                validate_band_request(request, self.document)
                return True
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
                saved = outcome.operation.materialized_smoothing
                self._smoothing_operation = outcome.operation
                self._numerical_preview_result = saved
                self._draw_smoothing_spectrum(self.active_spectrum(), saved, preserve_x_range=True)
                message, warnings = "Preview ready", saved.result.warnings
            elif isinstance(panel, BandWorkspace):
                self._numerical_preview_result = preview = BandDetectionPreview.from_outcome(outcome)
                self._redraw_active_spectrum(preserve_view=True)
                self._set_numerical_status(panel, preview.message, can_apply=True)
                return True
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
        had_band_preview = isinstance(self._numerical_preview_result, BandDetectionPreview)
        self._clear_numerical_preview()
        if panel is not None and panel is self._active_processing_panel:
            self._set_numerical_status(panel, message or "The preview failed.", error=True)
            if redraw and isinstance(panel, SmoothPanel):
                self._draw_smoothing_spectrum(self.active_spectrum(), preserve_x_range=True)
            elif redraw and had_band_preview:
                self._redraw_active_spectrum(preserve_view=True)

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
            if isinstance(result, BandDetectionPreview) and isinstance(panel, BandWorkspace):
                message = result.apply(self.document)
                self._clear_numerical_preview()
                self._refresh_band_workspace()
                self._bands_changed()
                self._set_numerical_status(panel, message)
                return
            if not isinstance(result, MaterializedSmoothing):
                raise ValueError("No current smoothing preview to apply.")
            preview_range = self.spectrum_plot.viewRange()
            request.commit(self.processing_controller, self._smoothing_operation)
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

    def _band_detection_preview(self) -> BandDetectionPreview | None:
        preview = getattr(self, "_numerical_preview_result", None)
        if not isinstance(preview, BandDetectionPreview):
            return None
        if not band_request_is_current(preview.request, self.document):
            self._numerical_preview_failed(preview.request, _STALE, "", redraw=False)
            return None
        return preview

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
