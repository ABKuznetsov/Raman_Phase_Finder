from __future__ import annotations

from collections import OrderedDict
from dataclasses import replace
from typing import TYPE_CHECKING

import numpy as np

from vibrational_finder.interface_model.language import tr
from vibrational_finder.processing_controller import SpectrumProcessingController
from vibrational_finder.band_controller import BandController
from vibrational_finder.models import ObservedSpectrum
from vibrational_finder.phase_subtraction_work import (
    PhaseFitController, PhaseFitKey, PhaseFitOutcome, PhaseFitRequest, PhaseFitResult, phase_fit_key,
)
from vibrational_finder.plot_view_commands import apply_plot_view_command
from vibrational_finder.plugins.peak_shapes import GAUSSIAN_ID, GAUSSIAN_VERSION
from vibrational_finder.plugin_api.background import BASELINE_SLOT, BackgroundResult, MethodRef, Scalar
from vibrational_finder.plugin_api.common import freeze_parameters
from vibrational_finder.plugin_api.processing import BAND_DETECTION_SLOT, SMOOTHING_SLOT
from vibrational_finder.plugin_host.background_history import (
    MaterializedBackground, background_input_digest, spectrum_view_for_background,
)
from vibrational_finder.processing_state import ProcessingOperation
from vibrational_finder.services.phase_deconvolution import (
    PHASE_SUBTRACTION_METADATA, PhaseSubtractionFit, unpack_subtraction,
)
from vibrational_finder.services.preprocessing_service import ARPLS_METHOD, auto_smoothing_window
from vibrational_finder.ui.analysis_job_controller import AnalysisJobController
from vibrational_finder.ui.native_background_work import NativeBackgroundOutcome, NativeBackgroundRequest, NativeBackgroundWork
from vibrational_finder.ui.numerical_processing_actions import NumericalProcessingActionsMixin
from vibrational_finder.ui.phase_deconvolution_panel import PhaseDeconvolutionPanel
from vibrational_finder.ui.preprocessing_panels import (
    BackgroundRemovalPanel,
    DespikePanel,
    SmoothPanel,
    preprocessing_panel_style,
)
from vibrational_finder.ui.spectrum_transform_panels import (
    AxisCalibrationPanel,
    CropPanel,
    NormalizationPanel,
)
from vibrational_finder.ui.vibrational_plot import show_observed_spectrum
from vibrational_finder.ui.band_workspace import BandWorkspace

if TYPE_CHECKING:
    from vibrational_finder.plugin_host.background_releases import BackgroundMethodSpec, BackgroundReleases

class SpectrumProcessingActionsMixin(NumericalProcessingActionsMixin):
    """Connect inline spectroscopy editors to the transactional processing core."""

    def _init_spectrum_processing_actions(self) -> None:
        self.processing_controller = SpectrumProcessingController(self.document)
        self.band_controller = BandController(self.document)
        self._active_processing_key: str | None = None
        self._active_processing_panel = None
        self._processing_previous_range: list[list[float]] | None = None
        self._processing_preview_operation: ProcessingOperation | None = None
        self._native_background_request: NativeBackgroundRequest | None = None
        self._native_background_result: BackgroundResult | None = None
        self._background_releases: BackgroundReleases | None = None
        self._phase_subtraction_preview: PhaseSubtractionFit | None = None
        self._phase_fit_request: PhaseFitRequest | None = None
        self._phase_fit_key: PhaseFitKey | None = None
        self._phase_fit_cache: OrderedDict[PhaseFitKey, PhaseFitResult] = OrderedDict()
        self._stored_subtraction_cache = OrderedDict()
        self.phase_subtraction_job_controller = AnalysisJobController(
            PhaseFitController(self._apply_phase_fit), self, lane=self._background_lane,
        )
        self.phase_subtraction_job_controller.failed_for_request.connect(self._phase_fit_failed)
        self.native_background_job_controller = AnalysisJobController(
            NativeBackgroundWork(self._show_native_background), self, lane=self._background_lane,
        )
        self.native_background_job_controller.failed_for_request.connect(self._native_background_failed)
        self._init_numerical_processing()
        self._syncing_transform_indicators = False
        self._refresh_processing_controls()

    def apply_project_state(self, state, *, path=None, take_ownership=False) -> None:
        self.cancel_processing_preview()
        if hasattr(self, "_plugin_native_plot"):
            self._cancel_presentation_selection()
        if hasattr(self, "_analysis_preview_dispatcher"):
            self._invalidate_plugin_analysis_selection()
        self._phase_fit_cache.clear()
        self._stored_subtraction_cache.clear()
        super().apply_project_state(state, path=path, take_ownership=take_ownership)

    def _open_smooth_panel(self, method: MethodRef | None = None) -> None:
        spectrum = self.active_spectrum()
        if spectrum is None:
            self._refresh_processing_controls()
            return
        panel = SmoothPanel(auto_smoothing_window(np.asarray(spectrum.x), np.asarray(spectrum.y)), detached_preview=True)
        panel.set_methods(self._available_numerical_methods(SMOOTHING_SLOT))
        if not self._select_plugin_processing_method(panel, method):
            return
        self._mount_processing_panel("smooth", panel)
        if method is not None:
            self._reveal_processing_section("smooth")

    def _open_background_panel(self, method: MethodRef | None = None) -> None:
        if self.active_spectrum() is None:
            self._refresh_processing_controls()
            return
        panel = BackgroundRemovalPanel(native_preview=True)
        panel.set_background_methods(self._available_numerical_methods(BASELINE_SLOT))
        if not self._select_plugin_processing_method(panel, method):
            return
        self._mount_processing_panel("background", panel)
        if method is not None:
            self._reveal_processing_section("background")

    def _select_plugin_processing_method(
        self, panel: SmoothPanel | BackgroundRemovalPanel | BandWorkspace, method: MethodRef | None,
    ) -> bool:
        if method is None or panel.select_external_method(method):
            return True
        panel.deleteLater()
        self.statusBar().showMessage(tr("This processing method is no longer available."), 5000)
        return False

    def _reveal_processing_section(self, section: str) -> None:
        self.right_tabs.setCurrentWidget(self.action_bar)
        self.action_bar.reveal_processing_section(section)

    def _ensure_background_releases(self) -> BackgroundReleases:
        if self._background_releases is None:
            from vibrational_finder.plugin_host.background_releases import BackgroundReleases

            self._background_releases = BackgroundReleases()
        return self._background_releases

    def _available_numerical_methods(self, slot: str) -> tuple[BackgroundMethodSpec, ...]:
        try:
            return tuple(spec for spec in self._ensure_background_releases().available()
                         if getattr(spec, "slot", BASELINE_SLOT) == slot)
        except (OSError, ValueError, RecursionError):
            return ()

    def refresh_background_methods(self) -> None:
        """Refresh exact releases without selecting or rerunning a new method."""
        panel = self._active_processing_panel
        if not isinstance(panel, BackgroundRemovalPanel):
            return
        previous = panel.external_method()
        panel.set_background_methods(self._available_numerical_methods(BASELINE_SLOT))
        if previous is not None and panel.external_method() != previous:
            self._clear_native_background()
            panel.set_native_preview(
                "The selected method changed. Choose a method or click Auto to preview again.", can_apply=False,
            )
            self._restore_native_background_plot(self.active_spectrum())

    def refresh_numerical_methods(self) -> None:
        self.refresh_background_methods()
        panel = self._active_processing_panel
        if isinstance(panel, SmoothPanel):
            previous = panel.external_method()
            panel.set_methods(self._available_numerical_methods(SMOOTHING_SLOT))
            if previous is not None and panel.external_method() != previous:
                self._clear_numerical_preview()
                panel.set_preview_status("The selected method changed. Choose a method to preview again.", can_apply=False)
                self._restore_native_background_plot(self.active_spectrum())
        elif isinstance(panel, BandWorkspace):
            panel.set_methods(self._available_numerical_methods(BAND_DETECTION_SLOT))

    def _open_phase_deconvolution_panel(self) -> None:
        spectrum = self.active_spectrum()
        if spectrum is None:
            return
        self.cancel_processing_preview()
        self._processing_previous_range = self.spectrum_plot.viewRange()
        settings = self.project.ui.plot_view_settings
        panel = PhaseDeconvolutionPanel(
            {}, settings.get("subtraction_phase_layers", {}),
            display_spec=self.presentation.spec.phase_display,
            background_visible=settings.get("subtraction_background_visible"),
            experiment_visible=settings.get("subtraction_experiment_visible"),
            residual_visible=settings.get("subtraction_residual_visible"),
            peak_shape=self._preferred_phase_peak_shape(spectrum.id),
        )
        self.action_bar.set_section_editor("phase_deconvolution", panel)
        self._active_processing_key = "phase_deconvolution"
        self._active_processing_panel = panel
        self._bind_editor_actions(panel, phase_output=True)
        self._fit_phase_deconvolution()

    def _preferred_phase_peak_shape(self, spectrum_id: str) -> tuple[str, str]:
        shapes = self.project.ui.plot_view_settings.get("phase_peak_shapes")
        choice = shapes.get(spectrum_id) if isinstance(shapes, dict) else None
        if isinstance(choice, (list, tuple)) and len(choice) == 2 and all(isinstance(item, str) and item for item in choice):
            return choice[0], choice[1]
        profile = self.project.profile_states.get(spectrum_id)
        saved = profile.phase_fit.fit if profile is not None and profile.phase_fit is not None else None
        if saved is not None:
            return saved.peak_shape_id, saved.peak_shape_version
        return GAUSSIAN_ID, GAUSSIAN_VERSION

    def _set_phase_peak_shape(self, identifier: str, version: str) -> None:
        spectrum = self.active_spectrum()
        if spectrum is None:
            return
        settings = self.project.ui.plot_view_settings
        shapes = settings.get("phase_peak_shapes")
        if not isinstance(shapes, dict):
            shapes = settings["phase_peak_shapes"] = {}
        shapes[spectrum.id] = [identifier, version]
        self.document.mark_changed()
        self._fit_phase_deconvolution()

    def _store_phase_display_settings(self, field: str, visible: bool) -> None:
        if isinstance(self._active_processing_panel, PhaseDeconvolutionPanel):
            if apply_plot_view_command(self.document, {field: visible}):
                self._redraw_active_spectrum(preserve_x_range=True)

    def _fit_phase_deconvolution(self) -> None:
        panel = self._active_processing_panel
        spectrum = self.active_spectrum()
        if not isinstance(panel, PhaseDeconvolutionPanel) or spectrum is None:
            return
        self._clear_phase_deconvolution()
        key = self._current_phase_fit_key()
        if key is None:
            self._show_phase_fit_result(panel, PhaseFitResult({}, None))
            return
        profile = self.project.profile_states[spectrum.id]
        saved = profile.phase_fit
        if saved is not None and saved.fit is not None and (
            saved.fit.peak_shape_id, saved.fit.peak_shape_version
        ) == (key.peak_shape_id, key.peak_shape_version):
            cached = saved
        else:
            cached = self._phase_fit_cache.get(key)
        if cached is not None:
            if key in self._phase_fit_cache:
                self._phase_fit_cache.move_to_end(key)
            if profile.phase_fit is not cached:
                profile.phase_fit = cached
                self.document.mark_changed()
            self._phase_fit_key = key
            self._show_phase_fit_result(panel, cached)
            return
        panel.set_phases({}, {})
        panel.update_fit("Calculating phase subtraction…")
        self._redraw_active_spectrum(preserve_x_range=True)
        request = PhaseFitRequest.snapshot(key, spectrum, profile.selected_results)
        self._phase_fit_request = request
        self.phase_subtraction_job_controller.start(request)

    def _current_phase_fit_key(self) -> PhaseFitKey | None:
        spectrum = self.active_spectrum()
        profile = self.project.profile_states.get(spectrum.id) if spectrum is not None else None
        if spectrum is None or profile is None or not profile.selected_results:
            return None
        shape, version = self._preferred_phase_peak_shape(spectrum.id)
        return phase_fit_key(
            spectrum, profile.processing.revision, profile.selected_results,
            peak_shape_id=shape, peak_shape_version=version,
        )

    def _apply_phase_fit(self, outcome: PhaseFitOutcome) -> bool:
        panel = self._active_processing_panel
        request = outcome.request
        if request is not self._phase_fit_request or not isinstance(panel, PhaseDeconvolutionPanel):
            return False
        self._phase_fit_request = None
        if request.key != self._current_phase_fit_key():
            self._fit_phase_deconvolution()
            return False
        self._phase_fit_key = request.key
        profile = self.project.profile_states[request.key.spectrum_id]
        profile.phase_fit = outcome.result
        self.document.mark_changed()
        self._phase_fit_cache[request.key] = outcome.result
        self._phase_fit_cache.move_to_end(request.key)
        while len(self._phase_fit_cache) > 4:
            self._phase_fit_cache.popitem(last=False)
        self._show_phase_fit_result(panel, outcome.result)
        return True

    def _phase_fit_failed(self, request: PhaseFitRequest, message: str, _details: str) -> None:
        panel = self._active_processing_panel
        if request is self._phase_fit_request and isinstance(panel, PhaseDeconvolutionPanel):
            self._phase_fit_request = None
            panel.update_fit(message)

    def _refresh_phase_subtraction_rows(self, references=None) -> None:
        panel = self._active_processing_panel
        spectrum = self.active_spectrum()
        if not isinstance(panel, PhaseDeconvolutionPanel) or spectrum is None:
            return
        if references is None:
            references = {key: bands for key, (_name, _color, bands) in panel.phases.items()}
        profile = self.project.profile_states.get(spectrum.id)
        selected = profile.selected_results if profile is not None else ()
        phases = {
            candidate.key: (
                candidate.name or candidate.entry_id,
                self.project.candidate_colors.get(candidate.key, "#1a73e8"), references[candidate.key],
            )
            for result in selected if (candidate := result.candidate).key in references
        }
        panel.set_phases(phases, self.project.ui.plot_view_settings.get("subtraction_phase_layers", {}))

    def _show_phase_fit_result(self, panel: PhaseDeconvolutionPanel, result: PhaseFitResult) -> None:
        self._refresh_phase_subtraction_rows(result.references)
        fit = self._phase_subtraction_preview = result.fit
        if fit is None:
            panel.update_fit("Accept a phase with reference bands first.")
        elif fit.bands:
            removed = sum(band.removed for band in fit.bands)
            shared = sum(band.ambiguous for band in fit.bands)
            panel.update_fit(
                f"Resolved bands: {removed} subtracted · {len(fit.bands) - removed} retained ({shared} shared or ambiguous).",
                can_save=removed > 0,
                can_export=True,
            )
        else:
            panel.update_fit("No resolved bands were found in the measured spectrum.", can_export=True)
        self._redraw_active_spectrum(preserve_x_range=True)

    def _subtraction_phase_info(self):
        panel = self._active_processing_panel
        if isinstance(panel, PhaseDeconvolutionPanel):
            return {key: (name, color) for key, (name, color, _bands) in panel.phases.items()}
        return {}

    def _plotted_subtraction(self, spectrum):
        if spectrum is None:
            return {}, (), None
        fit = self._phase_subtraction_preview
        if fit is not None and spectrum.id == self.project.active_spectrum_key:
            return self._subtraction_phase_info(), fit.bands, (fit.x, fit.background)
        metadata = self.project.sample_metadata.get(spectrum.id, {})
        stored = metadata.get(PHASE_SUBTRACTION_METADATA)
        if not stored:
            return {}, (), None
        cache = self._stored_subtraction_cache
        key = (spectrum.id, stored)
        if key not in cache:
            cache[key] = unpack_subtraction(stored)
            if len(cache) > 8:
                cache.popitem(last=False)
        cache.move_to_end(key)
        return cache[key]

    def _save_phase_output(self) -> None:
        panel = self._active_processing_panel
        spectrum, fit = self.active_spectrum(), self._phase_subtraction_preview
        if not isinstance(panel, PhaseDeconvolutionPanel) or spectrum is None or fit is None:
            return
        if self._phase_fit_key != self._current_phase_fit_key():
            self._fit_phase_deconvolution()
            self._redraw_active_spectrum(preserve_x_range=True)
            return
        try:
            saved = self.processing_controller.save_phase_subtraction(spectrum.id, fit, self._subtraction_phase_info())
        except ValueError as exc:
            panel.update_fit(str(exc), can_export=True)
            return
        self._clear_processing_editor()
        self._refresh_project_tree()
        self.set_active_spectrum(saved.id)
        self.statusBar().showMessage(f"Saved: {saved.name}", 6000)

    def _clear_phase_deconvolution(self) -> None:
        self._phase_fit_request = None
        self._phase_fit_key = None
        self._phase_subtraction_preview = None
        self.phase_subtraction_job_controller.cancel()

    def fit_active_plot(self) -> None:
        if self._active_processing_key in {None, "bands", "phase_deconvolution"}:
            self._redraw_active_spectrum()
        else:
            self.spectrum_plot.enableAutoRange()

    def _open_despike_panel(self) -> None:
        if self.active_spectrum() is None:
            self._refresh_processing_controls()
            return
        self._mount_processing_panel("despike", DespikePanel())

    def _open_crop_panel(self) -> None:
        spectrum = self.active_spectrum()
        if spectrum is None:
            self._refresh_processing_controls()
            return
        self._mount_processing_panel("crop", CropPanel(list(spectrum.x), spectrum.x_unit))

    def _open_normalization_panel(self) -> None:
        if self.active_spectrum() is None:
            self._refresh_processing_controls()
            return
        self._mount_processing_panel("normalize", NormalizationPanel())

    def _open_axis_calibration_panel(self) -> None:
        spectrum = self.active_spectrum()
        if spectrum is None:
            self._refresh_processing_controls()
            return
        self._mount_processing_panel("calibration", AxisCalibrationPanel(spectrum.x_unit))

    def _open_band_workspace(self, method: MethodRef | None = None) -> None:
        spectrum = self.active_spectrum()
        if spectrum is None:
            self._refresh_processing_controls()
            return
        workspace = BandWorkspace(self.band_controller)
        workspace.set_methods(self._available_numerical_methods(BAND_DETECTION_SLOT))
        if not self._select_plugin_processing_method(workspace, method):
            return
        self.cancel_processing_preview()
        workspace.set_spectrum(spectrum.id)
        self._bind_editor_actions(workspace, bands=True)
        self.action_bar.set_section_editor("bands", workspace)
        self._active_processing_key = "bands"
        self._active_processing_panel = workspace
        if method is not None:
            self._reveal_processing_section("bands")
            self.preview_active_processing()

    def _refresh_band_workspace(self) -> None:
        if self._active_processing_key == "bands" and isinstance(self._active_processing_panel, BandWorkspace):
            spectrum = self.active_spectrum()
            self._active_processing_panel.set_spectrum(spectrum.id if spectrum is not None else None)

    def _bands_changed(self) -> None:
        if hasattr(self, "_redraw_active_spectrum"):
            self._redraw_active_spectrum(preserve_view=True)

    def _mount_processing_panel(self, key: str, panel) -> None:
        self.cancel_processing_preview()
        self._processing_previous_range = self.spectrum_plot.viewRange()
        panel.setStyleSheet(preprocessing_panel_style(self._dark_theme))
        self.action_bar.set_section_editor(key, panel)
        self._active_processing_key = key
        self._active_processing_panel = panel
        self._bind_editor_actions(panel)
        self.preview_active_processing()

    def _operation_from_panel(self) -> ProcessingOperation | None:
        panel = self._active_processing_panel
        key = self._active_processing_key
        if panel is None or key is None:
            return None
        if key == "smooth":
            return ProcessingOperation(
                "smooth",
                {
                    "method": panel.method(),
                    "window": panel.window_size(),
                    "polyorder": panel.polyorder(),
                    "gaussian_sigma": panel.gaussian_sigma(),
                    "passes": panel.passes(),
                },
            )
        if key == "background":
            parameters = {
                "method": panel.method(),
                "degree": panel.degree(),
                "lam": panel.lambda_value(),
                "asymmetry": panel.asymmetry(),
                "half_window": panel.half_window(),
                "percentile": panel.floor_percentile(),
            }
            return ProcessingOperation("background", parameters)
        if key == "despike":
            return ProcessingOperation(
                "despike",
                {
                    "threshold": panel.threshold(),
                    "max_width": panel.max_width(),
                    "median_window": panel.median_window(),
                    "passes": panel.passes(),
                },
            )
        if key == "crop":
            return ProcessingOperation(
                "crop",
                {"minimum": panel.minimum(), "maximum": panel.maximum()},
            )
        if key == "normalize":
            return ProcessingOperation("normalize", {"mode": panel.mode()})
        if key == "calibration":
            return ProcessingOperation("axis_offset", {"offset": panel.offset()})
        return None

    def _background_choice(self, panel: BackgroundRemovalPanel) -> tuple[MethodRef, dict[str, Scalar]]:
        spec = panel.external_method()
        if spec is not None:
            return spec.method, dict(panel.external_parameters())
        if panel.method() == "auto":
            return ARPLS_METHOD, {"mode": "auto"}
        power = panel.log10_lambda()
        if panel.method() == "arpls" and power is not None:
            return ARPLS_METHOD, {"mode": "arpls", "log10_lambda": power}
        raise ValueError("Choose a supported Background method.")

    def _start_native_background(self, spectrum: ObservedSpectrum, panel: BackgroundRemovalPanel) -> None:
        self._clear_native_background()
        self._processing_preview_operation = None
        panel.set_native_preview("Calculating background preview…", can_apply=False)
        self._restore_native_background_plot(spectrum)
        try:
            method, parameters = self._background_choice(panel)
            view = spectrum_view_for_background(spectrum)
            request = NativeBackgroundRequest(
                id(self.document), id(self.project), self.document._generation, spectrum.id,
                self._processing_revision(spectrum.id), background_input_digest(view), view,
                method, freeze_parameters(parameters),
                self._ensure_background_releases() if panel.external_method() is not None else None,
            )
        except ValueError as exc:
            panel.set_native_preview(str(exc), can_apply=False)
            return
        self._native_background_request = request
        self.native_background_job_controller.start(request)

    def _processing_revision(self, spectrum_id: str) -> int:
        profile = self.project.profile_states.get(spectrum_id)
        return profile.processing.revision if profile is not None else 0

    def _native_background_is_current(self, request: NativeBackgroundRequest) -> bool:
        spectrum = self.active_spectrum()
        panel = self._active_processing_panel
        if (
            request is not self._native_background_request
            or id(self.document) != request.document_id or id(self.project) != request.project_id
            or self.document._generation is not request.generation
            or spectrum is None or spectrum.id != request.spectrum_id
            or self._processing_revision(spectrum.id) != request.processing_revision
            or not isinstance(panel, BackgroundRemovalPanel)
            or not panel.materialized_preview()
        ):
            return False
        try:
            method, parameters = self._background_choice(panel)
            if method != request.method or parameters != request.parameters:
                return False
            if request.releases is not None:
                request.releases.resolve(method)
            return background_input_digest(spectrum_view_for_background(spectrum)) == request.input_digest
        except (OSError, ValueError):
            return False

    def _restore_native_background_plot(self, spectrum: ObservedSpectrum | None) -> None:
        show_observed_spectrum(self.spectrum_plot, spectrum, preserve_x_range=True)
        self._apply_plot_appearance(spectrum=spectrum)
        if hasattr(self, "_restore_plugin_layers_on_native_draw"):
            self._restore_plugin_layers_on_native_draw()

    def _show_native_background(self, outcome: NativeBackgroundOutcome) -> bool:
        request, result = outcome.request, outcome.result
        if request is not self._native_background_request:
            return False
        panel = self._active_processing_panel
        if not self._native_background_is_current(request):
            self._native_background_failed(request, "The preview became stale. Change a setting to preview again.", "")
            return False
        self._native_background_result = result
        self._draw_native_background(result, preserve_x_range=True)
        panel.set_native_preview(f"Preview ready · {result.estimate.backend}", can_apply=True)
        return True

    def _draw_native_background(
        self, result: BackgroundResult, *, preserve_view: bool = False, preserve_x_range: bool = False,
    ) -> None:
        spectrum = self.active_spectrum()
        preview = replace(spectrum, x=list(result.input.x), y=list(result.corrected))
        show_observed_spectrum(
            self.spectrum_plot, preview, preview=True, background_y=list(result.estimate.baseline),
            preserve_view=preserve_view, preserve_x_range=preserve_x_range,
        )
        self._apply_plot_appearance(spectrum=preview)

    def _redraw_native_background_preview(self, *, preserve_view: bool, preserve_x_range: bool) -> bool:
        request, result = self._native_background_request, self._native_background_result
        if request is None or result is None:
            return False
        if not self._native_background_is_current(request):
            self._clear_native_background()
            panel = self._active_processing_panel
            if isinstance(panel, BackgroundRemovalPanel) and panel.materialized_preview():
                panel.set_native_preview("The preview became stale. Change a setting to preview again.", can_apply=False)
            return False
        self._draw_native_background(result, preserve_view=preserve_view, preserve_x_range=preserve_x_range)
        return True

    def _native_background_failed(self, request: NativeBackgroundRequest, message: str, _details: str) -> None:
        if request is not self._native_background_request:
            return
        self._clear_native_background()
        panel = self._active_processing_panel
        if isinstance(panel, BackgroundRemovalPanel):
            panel.set_native_preview(message or "The background preview failed.", can_apply=False)
            self._restore_native_background_plot(self.active_spectrum())

    def _clear_native_background(self) -> None:
        self._native_background_request = None
        self._native_background_result = None
        self.native_background_job_controller.cancel()

    def _commit_native_background(self, spectrum: ObservedSpectrum) -> None:
        request, result = self._native_background_request, self._native_background_result
        if request is None or result is None:
            return
        if not self._native_background_is_current(request):
            self._native_background_failed(request, "The preview became stale. Change a setting to preview again.", "")
            return
        preview_range = self.spectrum_plot.viewRange()
        try:
            material = MaterializedBackground(request.method, request.input_digest, request.parameters, result)
            operation = ProcessingOperation("materialized_background", {}, material)
            self.processing_controller.commit_materialized_background(
                spectrum.id, operation, expected_processing_revision=request.processing_revision,
                expected_input_digest=request.input_digest,
            )
        except ValueError as exc:
            self._native_background_failed(request, str(exc), "")
            return
        self._clear_processing_editor()
        self.set_active_spectrum(spectrum.id)
        self._restore_processing_view(preview_range)
        if request.releases is not None:
            self._refresh_processing_plugin_notices()

    def preview_active_processing(self) -> None:
        spectrum = self.active_spectrum()
        if spectrum is None:
            return
        panel = self._active_processing_panel
        if isinstance(panel, BandWorkspace) or (isinstance(panel, SmoothPanel) and panel.materialized_preview()):
            self._start_numerical_preview(spectrum, panel)
            return
        if isinstance(panel, BackgroundRemovalPanel):
            if panel.materialized_preview():
                self._start_native_background(spectrum, panel)
                return
            self._clear_native_background()
            panel.set_native_preview("", can_apply=True)
        operation = self._operation_from_panel()
        if operation is None:
            return
        try:
            preview = self.processing_controller.preview(spectrum.id, operation)
        except ValueError as exc:
            self._processing_preview_operation = None
            if hasattr(self._active_processing_panel, "set_error"):
                self._active_processing_panel.set_error(str(exc))
            self._restore_native_background_plot(spectrum)
            return
        if hasattr(self._active_processing_panel, "set_error"):
            self._active_processing_panel.set_error("")
        background_y = None
        if operation.kind == "background" and len(preview.y) == len(spectrum.y):
            background_y = (np.asarray(spectrum.y) - np.asarray(preview.y)).tolist()
        show_observed_spectrum(
            self.spectrum_plot,
            preview,
            preview=True,
            background_y=background_y,
            preserve_x_range=True,
        )
        self._apply_plot_appearance(spectrum=preview)
        self._processing_preview_operation = operation

    def apply_active_processing(self) -> None:
        spectrum = self.active_spectrum()
        if spectrum is None:
            return
        panel = self._active_processing_panel
        if isinstance(panel, BandWorkspace) or (isinstance(panel, SmoothPanel) and panel.materialized_preview()):
            self._commit_numerical_preview(spectrum)
            return
        if isinstance(panel, BackgroundRemovalPanel) and panel.materialized_preview():
            self._commit_native_background(spectrum)
            return
        operation = self._operation_from_panel()
        if operation is None:
            return
        spectrum_id = spectrum.id
        preview_range = (
            self.spectrum_plot.viewRange() if operation == self._processing_preview_operation else None
        )
        try:
            self.processing_controller.commit(spectrum_id, operation)
        except ValueError as exc:
            if hasattr(self._active_processing_panel, "set_error"):
                self._active_processing_panel.set_error(str(exc))
            return
        self._clear_processing_editor()
        self.set_active_spectrum(spectrum_id)
        self._restore_processing_view(preview_range)

    def _processing_section_collapsed(self, key: str) -> None:
        if key == self._active_processing_key:
            if key == "bands" and isinstance(self._active_processing_panel, BandWorkspace):
                self._active_processing_panel.invalidate_preview()
            else:
                self.cancel_processing_preview()

    def cancel_processing_preview(self) -> None:
        had_editor = self._active_processing_key is not None
        previous_range = self._processing_previous_range
        self._clear_processing_editor()
        if had_editor:
            if hasattr(self, "_redraw_active_spectrum"):
                self._redraw_active_spectrum()
            else:
                show_observed_spectrum(self.spectrum_plot, self.active_spectrum())
            self._restore_processing_view(previous_range)
        self._refresh_processing_controls()

    def _restore_processing_view(self, view_range: list[list[float]] | None) -> None:
        if view_range is not None:
            self.spectrum_plot.setRange(xRange=view_range[0], yRange=view_range[1], padding=0)

    def _clear_processing_editor(self) -> None:
        key = self._active_processing_key
        self._clear_native_background()
        self._clear_numerical_preview()
        self._clear_phase_deconvolution()
        self._active_processing_key = None
        self._active_processing_panel = None
        self._processing_previous_range = None
        self._processing_preview_operation = None
        if key is not None:
            self.action_bar.clear_section_editor(key, collapse=key == "phase_deconvolution")

    def _refresh_processing_plugin_notices(self) -> None:
        if (refresh := getattr(self, "_refresh_project_plugin_notice", None)) is not None:
            refresh()

    def undo_active_processing(self) -> None:
        spectrum = self.active_spectrum()
        if spectrum is None:
            return
        had_history = self.processing_controller.can_undo(spectrum.id)
        self.cancel_processing_preview()
        self.processing_controller.undo(spectrum.id)
        self.set_active_spectrum(spectrum.id)
        if had_history:
            self._refresh_processing_plugin_notices()

    def reset_active_processing(self) -> None:
        spectrum = self.active_spectrum()
        if spectrum is None:
            return
        had_history = self.processing_controller.can_undo(spectrum.id)
        self.cancel_processing_preview()
        self.processing_controller.reset(spectrum.id)
        self.set_active_spectrum(spectrum.id)
        if had_history:
            self._refresh_processing_plugin_notices()

    def _refresh_processing_controls(self) -> None:
        spectrum = self.active_spectrum()
        available = spectrum is not None
        self.action_bar.set_processing_available(
            available,
            "Import or select a Raman spectrum to enable processing.",
        )
        can_undo = available and self.processing_controller.can_undo(spectrum.id)
        self.action_bar.set_history_available(can_undo, can_undo)
        self.plot_control_bar.normalize_checkbox.setEnabled(available)
        self.plot_control_bar.axis_calibration_checkbox.setEnabled(available)
        self._sync_transform_indicators()

    def _processing_kinds(self) -> list[str]:
        spectrum = self.active_spectrum()
        if spectrum is None:
            return []
        profile = self.project.profile_states.get(spectrum.id)
        if profile is None:
            return []
        return [operation.kind for operation in profile.processing.operations]

    def _sync_transform_indicators(self) -> None:
        kinds = self._processing_kinds()
        self._syncing_transform_indicators = True
        try:
            self.plot_control_bar.axis_calibration_checkbox.setChecked(
                "axis_offset" in kinds or self._active_processing_key == "calibration"
            )
        finally:
            self._syncing_transform_indicators = False

    def _undo_last_transform_kind(self, kind: str) -> None:
        spectrum = self.active_spectrum()
        if spectrum is None:
            return
        kinds = self._processing_kinds()
        if kinds and kinds[-1] == kind:
            self.cancel_processing_preview()
            self.processing_controller.undo(spectrum.id)
            self.set_active_spectrum(spectrum.id)
        else:
            self._sync_transform_indicators()
