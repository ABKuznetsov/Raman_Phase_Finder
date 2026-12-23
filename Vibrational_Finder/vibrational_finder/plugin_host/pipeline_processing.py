"""Typed pipeline ports for exact built-in and released processing methods."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING

from vibrational_finder.cancellation import current_cancel_event
from vibrational_finder.core.incremental_processing import ProcessingStep
from vibrational_finder.core.scientific_options import (
    ARPLS_LOG10_LAMBDA, ARPLS_METHOD, NATIVE_BAND_DETECTOR, NATIVE_SMOOTHERS,
    NATIVE_SMOOTHING_DEFAULTS, BandDetectionOptions, native_smoothing_method,
)
from vibrational_finder.plugin_api.artifacts import (
    MAX_BANDS, ArtifactDiagnostics, ArtifactPayload, BandsResult, SpectrumResult, validate_artifact_parameters,
)
from vibrational_finder.plugin_api.background import (
    BASELINE_SLOT, BackgroundResult, MethodRef, SpectrumView, normalize_parameters,
)
from vibrational_finder.plugin_api.common import Parameters, freeze_parameters
from vibrational_finder.plugin_api.processing import (
    BAND_DETECTION_SLOT, SMOOTHING_SLOT, BandDetectionResult, SmoothingResult,
)

if TYPE_CHECKING:
    from vibrational_finder.plugin_host.background_releases import BackgroundMethodSpec, BackgroundReleases


_OUTPUTS = {
    BASELINE_SLOT: {"corrected": "spectrum", "baseline": "spectrum"},
    SMOOTHING_SLOT: {"smoothed": "spectrum"},
    BAND_DETECTION_SLOT: {"bands": "bands"},
}
PROCESSING_SLOTS = frozenset(_OUTPUTS)
_SMOOTHERS = {native_smoothing_method(name): name for name in NATIVE_SMOOTHERS}
_NATIVE_LABELS = {
    ARPLS_METHOD: "arPLS", NATIVE_BAND_DETECTOR: "Built-in band detection",
    native_smoothing_method("savgol"): "Savitzky–Golay",
    native_smoothing_method("moving"): "Moving average",
    native_smoothing_method("gaussian"): "Gaussian smoothing",
}
NATIVE_PROCESSING_METHODS = MappingProxyType({
    BASELINE_SLOT: (ARPLS_METHOD,), SMOOTHING_SLOT: tuple(_SMOOTHERS),
    BAND_DETECTION_SLOT: (NATIVE_BAND_DETECTOR,),
})


def _smoothing_parameters(method: MethodRef, parameters: Parameters) -> Parameters:
    name = _SMOOTHERS[method]
    if set(parameters) - {*NATIVE_SMOOTHING_DEFAULTS, "method"} or parameters.get("method", name) != name:
        raise ValueError("Parameters do not describe the selected smoothing method.")
    values = {**NATIVE_SMOOTHING_DEFAULTS, **parameters, "method": name}
    # Keep window and polynomial degree within the desktop method's limits;
    # a large Savitzky–Golay fit has substantial memory cost.
    for key, maximum in (("window", 101), ("polyorder", 5), ("passes", 100)):
        value = values[key]
        if type(value) is not int or not 1 <= value <= maximum:
            raise ValueError(f"Smoothing parameter {key} must be an integer between 1 and {maximum}.")
    sigma = values["gaussian_sigma"]
    if type(sigma) not in (int, float) or not 0 < sigma <= 100:
        raise ValueError("Gaussian sigma must be positive and no greater than 100.")
    return freeze_parameters(values)


def _detector_parameters(parameters: Parameters) -> Parameters:
    defaults = asdict(BandDetectionOptions(backend="scipy"))
    if set(parameters) - defaults.keys():
        raise ValueError("Unknown built-in band detector parameter.")
    values = {**defaults, **parameters}
    for key in ("min_prominence", "min_distance_cm1", "min_width_cm1"):
        if type(values[key]) not in (int, float) or values[key] < 0:
            raise ValueError(f"Band detection parameter {key} must be a nonnegative number.")
    if type(values["max_bands"]) is not int or not 1 <= values["max_bands"] <= MAX_BANDS:
        raise ValueError(f"Maximum bands must be an integer between 1 and {MAX_BANDS}.")
    direction = values["direction"]
    if not isinstance(direction, str) or direction.strip().lower() not in {
        "auto", "positive", "negative", "minima", "down",
    }:
        raise ValueError("Unsupported band detection direction.")
    values["direction"] = direction.strip().lower()
    backend = values["backend"]
    if not isinstance(backend, str) or backend.strip().lower() != "scipy":
        raise ValueError("Built-in workflow band detection requires backend='scipy'.")
    values["backend"] = "scipy"
    if values["fit_peaks"] is not False:
        raise ValueError("Built-in workflow band detection does not support peak fitting.")
    if not isinstance(values["fit_profile"], str) or not values["fit_profile"].strip():
        raise ValueError("Band detection fit_profile must be a profile name.")
    return freeze_parameters(values)


def _scipy_detector_version(spectrum: SpectrumView) -> str:
    from vibrational_finder.services.reference_card_io import is_raman_shift_unit

    if not is_raman_shift_unit(spectrum.x_unit):
        raise ValueError("Built-in workflow band detection requires a Raman-shift axis in cm⁻¹.")
    try:
        from scipy import __version__

        from vibrational_finder import band_detection
    except ImportError as exc:
        raise ValueError("Built-in workflow band detection requires SciPy signal processing.") from exc
    if band_detection.find_peaks is None or band_detection.peak_widths is None:
        raise ValueError("Built-in workflow band detection requires SciPy signal processing.")
    return __version__


@dataclass(frozen=True, slots=True)
class ProcessingPipelineResult:
    outputs: tuple[tuple[str, str, ArtifactPayload], ...]
    parameters: Parameters
    diagnostics: ArtifactDiagnostics
    effective_parameters: Parameters = field(default_factory=lambda: freeze_parameters({}))


@dataclass(frozen=True, slots=True)
class ProcessingPipelineMethod:
    slot: str
    method: MethodRef
    label: str
    external: BackgroundMethodSpec | None = None

    @property
    def inputs(self) -> dict[str, str]:
        return {"spectrum": "spectrum"}

    @property
    def outputs(self) -> dict[str, str]:
        return dict(_OUTPUTS[self.slot])

    def normalize(self, parameters: Parameters) -> Parameters:
        values = validate_artifact_parameters(parameters)
        if self.external is not None:
            return validate_artifact_parameters(normalize_parameters(self.external.parameters, values))
        if self.slot == BASELINE_SLOT:
            if set(values) - {"log10_lambda"}:
                raise ValueError("Built-in arPLS accepts only log10_lambda, or no parameters for Auto.")
            return freeze_parameters(normalize_parameters((ARPLS_LOG10_LAMBDA,), values)) if values else values
        if self.slot == SMOOTHING_SLOT:
            return _smoothing_parameters(self.method, values)
        return _detector_parameters(values)

    def execute(
        self, spectrum: SpectrumView, parameters: Parameters, releases: BackgroundReleases | None = None,
        *, processing: ProcessingStep | None = None,
    ) -> ProcessingPipelineResult:
        from vibrational_finder.plugin_host.numerical_methods import execute_numerical_method

        event = current_cancel_event.get()
        values = self.normalize(parameters)
        native_detector = self.slot == BAND_DETECTION_SLOT and self.method.digest is None
        scipy_version = _scipy_detector_version(spectrum) if native_detector else None
        execution = execute_numerical_method(
            self.slot, self.method, spectrum, values, releases=releases,
            cancelled=event.is_set if event is not None else None, processing=processing,
        )
        result = execution.result
        if self.slot == BASELINE_SLOT and isinstance(result, BackgroundResult):
            estimate = result.estimate
            return ProcessingPipelineResult(
                (
                    ("corrected", "Corrected spectrum", SpectrumResult(execution.processed)),
                    ("baseline", "Estimated baseline", SpectrumResult(execution.baseline)),
                ), execution.parameters,
                ArtifactDiagnostics(estimate.backend, estimate.backend_version, estimate.warnings),
                estimate.effective_parameters,
            )
        if self.slot == SMOOTHING_SLOT and isinstance(result, SmoothingResult):
            smoothed = SpectrumResult(execution.processed)
            return ProcessingPipelineResult(
                (("smoothed", "Smoothed spectrum", smoothed),), execution.parameters,
                ArtifactDiagnostics(warnings=result.warnings),
            )
        if self.slot == BAND_DETECTION_SLOT and isinstance(result, BandDetectionResult):
            # The native detector normalizes intensity and prominence; workers
            # report intensities in the supplied spectrum's measured units.
            y_unit = "relative" if native_detector else spectrum.y_unit
            bands = BandsResult(result.bands, spectrum.x_unit, y_unit)
            return ProcessingPipelineResult(
                (("bands", "Detected bands", bands),), execution.parameters,
                ArtifactDiagnostics(
                    backend="scipy.signal.find_peaks" if native_detector else None,
                    backend_version=scipy_version, warnings=result.warnings,
                ),
            )
        raise ValueError("The method did not return the result expected for its processing slot.")


def processing_method(
    slot: str, method: MethodRef, *, external: BackgroundMethodSpec | None = None,
) -> ProcessingPipelineMethod:
    """Resolve only the named method; released methods need an approved catalog spec."""
    if slot not in PROCESSING_SLOTS:
        raise ValueError("Unsupported workflow processing slot.")
    if type(method) is not MethodRef or type(method.contract_version) is not int:
        raise ValueError("A workflow step requires an exact processing method reference.")
    if method.digest is None:
        if method not in NATIVE_PROCESSING_METHODS[slot]:
            raise ValueError("The exact built-in method is not available in this processing slot.")
        return ProcessingPipelineMethod(slot, method, _NATIVE_LABELS[method])
    if method.plugin_id == "raman" or external is None or external.method != method or external.slot != slot:
        raise ValueError("The exact installed, approved method is not available in this processing slot.")
    return ProcessingPipelineMethod(slot, method, external.label, external)
