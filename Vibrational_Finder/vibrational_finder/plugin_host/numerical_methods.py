"""Dispatch selected numerical methods against detached data without Qt."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from functools import cached_property
from typing import TYPE_CHECKING, cast

from vibrational_finder.cancellation import JobCancelled, checkpoint
from vibrational_finder.core.incremental_processing import ProcessingStep
from vibrational_finder.core.models import SignalKind, SignalTrace, SpectralBand
from vibrational_finder.core.scientific_options import (
    ARPLS_LOG10_LAMBDA, ARPLS_METHOD, NATIVE_SMOOTHERS, NATIVE_SMOOTHING_DEFAULTS, BandDetectionOptions,
    NATIVE_BAND_DETECTOR as NATIVE_BAND_DETECTOR, native_smoothing_method as native_smoothing_method,
)
from vibrational_finder.plugin_api.background import (
    BASELINE_SLOT, BackgroundResult, MethodRef, SpectrumView, normalize_parameters,
)
from vibrational_finder.plugin_api.common import BandView, Parameters, freeze_parameters
from vibrational_finder.plugin_api.processing import (
    BAND_DETECTION_SLOT, SMOOTHING_SLOT, BandDetectionResult, SmoothingResult,
)

if TYPE_CHECKING:
    from vibrational_finder.plugin_host.background_releases import BackgroundReleases


@dataclass(frozen=True)
class NumericalExecution:
    result: BackgroundResult | SmoothingResult | BandDetectionResult
    parameters: Parameters
    spectrum: SpectrumView = field(repr=False)

    @cached_property
    def processed(self) -> SpectrumView:
        """Validate each immutable output vector once, even across workflow runs."""
        if isinstance(self.result, BackgroundResult):
            return replace(self.spectrum, y=self.result.corrected)
        if isinstance(self.result, SmoothingResult):
            return replace(self.spectrum, y=self.result.y)
        raise ValueError("A detector does not produce a spectrum.")

    @cached_property
    def baseline(self) -> SpectrumView:
        if not isinstance(self.result, BackgroundResult):
            raise ValueError("Only a background calculation produces a baseline.")
        return replace(self.spectrum, y=self.result.estimate.baseline)


def check_method_cancelled(cancelled: Callable[[], bool] | None) -> None:
    checkpoint()
    if cancelled is not None and cancelled():
        raise JobCancelled()


def detect_bands(trace: SignalTrace, options: BandDetectionOptions) -> list[SpectralBand]:
    # External numerical methods need not load the native detector or SciPy.
    from vibrational_finder.band_detection import detect_bands as detect

    return detect(trace, options)


def _native_band_result(
    spectrum: SpectrumView, kind: SignalKind, options: BandDetectionOptions,
) -> BandDetectionResult:
    trace = SignalTrace(list(spectrum.x), list(spectrum.y), kind=kind, x_unit=spectrum.x_unit, y_unit=spectrum.y_unit)
    return BandDetectionResult(tuple(BandView(
        position=band.position, intensity=band.intensity, width=band.width,
        mode=band.mode, vibration=band.assignment, prominence=band.prominence, confidence=band.confidence,
    ) for band in detect_bands(trace, options)))


def execute_numerical_method(
    slot: str, method: MethodRef, spectrum: SpectrumView, parameters: Parameters, *,
    releases: BackgroundReleases | None = None, kind: SignalKind = SignalKind.RAMAN,
    cancelled: Callable[[], bool] | None = None,
    processing: ProcessingStep | None = None,
) -> NumericalExecution:
    """Run exactly one selected baseline, smoother or detector, never its siblings."""
    check_method_cancelled(cancelled)
    if slot not in {BASELINE_SLOT, SMOOTHING_SLOT, BAND_DETECTION_SLOT}:
        raise ValueError("Unsupported numerical method slot.")
    baseline = slot == BASELINE_SLOT
    smoothing = slot == SMOOTHING_SLOT
    if method.digest is not None:
        if releases is None:
            raise ValueError("The exact external method requires a release catalog.")
        verified = releases.resolve(method)
        if verified.spec.slot != slot:
            raise ValueError("The selected release does not provide the requested numerical slot.")
        values = normalize_parameters(verified.spec.parameters, parameters)
        options = {"cancelled": cancelled}
        entrypoint = getattr(verified.spec, "entrypoint", None)
        if entrypoint is not None:
            options["entrypoint"] = entrypoint
        if baseline:
            operation = releases.runner.run
        else:
            operation = releases.runner.smooth if smoothing else releases.runner.detect
        processing = None

        def compute():
            return operation(verified.source, spectrum, values, **options)
    elif baseline:
        from vibrational_finder.services.preprocessing_service import correct_background_arpls

        if method != ARPLS_METHOD:
            raise ValueError("The exact built-in background method is not available.")
        log10_lambda = cast(int | None, parameters.get("log10_lambda"))
        if set(parameters) - {"log10_lambda"} or ("log10_lambda" in parameters and log10_lambda is None):
            raise ValueError("Built-in arPLS accepts only log10_lambda, or no parameters for Auto.")
        values = normalize_parameters((ARPLS_LOG10_LAMBDA,), parameters) if parameters else {}

        def compute():
            return correct_background_arpls(spectrum, log10_lambda=log10_lambda)
    elif smoothing:
        name = next((name for name in NATIVE_SMOOTHERS if native_smoothing_method(name) == method), None)
        if name is None:
            raise ValueError("The exact built-in smoothing method is not available.")
        if set(parameters) - {*NATIVE_SMOOTHING_DEFAULTS, "method"} or parameters.get("method", name) != name:
            raise ValueError("Parameters do not describe the selected smoothing method.")
        values = {**NATIVE_SMOOTHING_DEFAULTS, **parameters, "method": name}
        from vibrational_finder.services.spectrum_processing import smooth_spectrum_view

        def compute():
            return smooth_spectrum_view(spectrum, values)
    else:
        if method != NATIVE_BAND_DETECTOR:
            raise ValueError("The exact built-in band detector is not available.")
        try:
            options = BandDetectionOptions(**parameters)
        except TypeError as exc:
            raise ValueError("Invalid built-in band detector parameters.") from exc
        values = asdict(options)
        if options.backend != "scipy" or options.fit_peaks:
            processing = None

        def compute():
            return _native_band_result(spectrum, kind, options)

    def calculate():
        result = compute()
        check_method_cancelled(cancelled)
        if baseline and (not isinstance(result, BackgroundResult) or result.input != spectrum):
            raise ValueError("The background result must match the requested spectrum, including its units.")
        return NumericalExecution(result, freeze_parameters(values), spectrum)

    if processing is None:
        return calculate()
    execution = processing.evaluate(slot, method, spectrum, kind, values, calculate, cancelled)
    check_method_cancelled(cancelled)
    return execution
