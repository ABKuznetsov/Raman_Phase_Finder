"""Detached, cancellable processing previews for approved methods."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING

from vibrational_finder.cancellation import current_cancel_event
from vibrational_finder.core.incremental_processing import ProcessingStep
from vibrational_finder.core.models import SignalKind
from vibrational_finder.core.scientific_options import BandDetectionOptions, NATIVE_BAND_DETECTOR, native_smoothing_method
from vibrational_finder.core.task_runtime import run_core_task
from vibrational_finder.models import SpectralBand
from vibrational_finder.plugin_api.background import BackgroundResult, MethodRef, Scalar, SpectrumView
from vibrational_finder.plugin_api.common import freeze_parameters
from vibrational_finder.plugin_api.processing import (
    BAND_DETECTION_SLOT, SMOOTHING_SLOT, BandDetectionResult, SmoothingResult,
)
from vibrational_finder.plugin_host.background_history import background_input_digest, spectrum_view_for_background
from vibrational_finder.plugin_host.numerical_methods import execute_numerical_method
from vibrational_finder.plugin_host.smoothing_history import MaterializedSmoothing
from vibrational_finder.processing_state import MATERIALIZED_SMOOTHING_OPERATION, ProcessingOperation

if TYPE_CHECKING:
    from vibrational_finder.plugin_host.background_releases import BackgroundReleases


def builtin_method(slot, parameters):
    if slot == SMOOTHING_SLOT:
        return native_smoothing_method(parameters["method"]), parameters
    if slot == BAND_DETECTION_SLOT:
        return NATIVE_BAND_DETECTOR, asdict(BandDetectionOptions(**parameters))
    raise ValueError("Unknown processing method.")


@dataclass(frozen=True, slots=True)
class NumericalPreviewRequest:
    generation: object
    spectrum_id: str
    processing_revision: int
    input_digest: str
    spectrum: SpectrumView
    kind: SignalKind
    slot: str
    method: MethodRef
    parameters: Mapping[str, Scalar]
    releases: BackgroundReleases | None = None
    document_revision: int | None = None

    @classmethod
    def snapshot(cls, document, spectrum, slot, method, parameters, releases=None):
        view = spectrum_view_for_background(spectrum)
        profile = document.state.profile_states.get(spectrum.id)
        return cls(document._generation, spectrum.id, profile.processing.revision if profile else 0,
                   background_input_digest(view), view, spectrum.kind, slot, method,
                   freeze_parameters(parameters), releases,
                   document.revision if slot == BAND_DETECTION_SLOT else None)

    def materialize(self, result: SmoothingResult) -> MaterializedSmoothing:
        return MaterializedSmoothing(self.method, self.input_digest, self.parameters, self.spectrum, result)

    def commit_smoothing(self, controller, saved: MaterializedSmoothing):
        operation = ProcessingOperation(MATERIALIZED_SMOOTHING_OPERATION, materialized_smoothing=saved)
        return controller.commit_materialized_smoothing(
            self.spectrum_id, operation, expected_processing_revision=self.processing_revision,
            expected_input_digest=self.input_digest)


@dataclass(frozen=True, slots=True)
class NumericalPreviewOutcome:
    request: NumericalPreviewRequest
    result: SmoothingResult | BandDetectionResult | BackgroundResult


def as_project_bands(result: BandDetectionResult, method: MethodRef) -> list[SpectralBand]:
    release = f"{method.plugin_id} {method.version} ({method.contribution_id}; SHA-256 {method.digest})"
    return [SpectralBand(
        position=band.position,
        intensity=band.intensity if band.intensity is not None else 1.0,
        width=band.width if band.width is not None else 0.0,
        prominence=band.prominence if band.prominence is not None else 0.0,
        mode=band.mode or "",
        assignment=band.vibration or "",
        confidence=band.confidence if band.confidence is not None else 1.0,
        source_comment=(
            f"Detected by {release}."
            + (f" Position uncertainty: {band.uncertainty:g} in axis units." if band.uncertainty is not None else "")
            + (" Intensity unspecified; equal weight used." if band.intensity is None else "")
            if method.digest is not None else ""
        ),
    ) for band in result.bands]


class NumericalPreviewWork:
    def __init__(self, apply: Callable[[NumericalPreviewOutcome], bool]) -> None:
        self.apply_if_current = apply

    @staticmethod
    def run(request: NumericalPreviewRequest) -> NumericalPreviewOutcome:
        event = current_cancel_event.get()

        def calculate():
            return execute_numerical_method(
                request.slot, request.method, request.spectrum, request.parameters,
                releases=request.releases, kind=request.kind, cancelled=event.is_set if event is not None else None,
                processing=ProcessingStep(request.generation),
            )

        execution = run_core_task(calculate)
        return NumericalPreviewOutcome(request, execution.result)
