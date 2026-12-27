"""Detached, cancellable processing previews for approved methods."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING

from vibrational_finder.cancellation import current_cancel_event
from vibrational_finder.core.incremental_processing import ProcessingStep
from vibrational_finder.core.recipe_history import cursor_for
from vibrational_finder.core.models import SignalKind
from vibrational_finder.core.scientific_options import ARPLS_METHOD, BandDetectionOptions, NATIVE_BAND_DETECTOR, native_smoothing_method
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
from vibrational_finder.processing_state import (
    MATERIALIZED_BACKGROUND_OPERATION, MATERIALIZED_SMOOTHING_OPERATION, ProcessingOperation,
)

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
    cursor: object = None

    @classmethod
    def snapshot(cls, document, spectrum, slot, method, parameters, releases=None):
        view = spectrum_view_for_background(spectrum)
        profile = document.state.profile_states.get(spectrum.id)
        return cls(document._generation, spectrum.id, profile.processing.revision if profile else 0,
                   background_input_digest(view), view, spectrum.kind, slot, method,
                   freeze_parameters(parameters), releases,
                   document.revision if slot == BAND_DETECTION_SLOT else None,
                   None if slot == BAND_DETECTION_SLOT else cursor_for(document, spectrum.id))

    def current(self, document, spectrum):
        if (document._generation is not self.generation or spectrum is None
                or spectrum.id != self.spectrum_id or spectrum.kind is not self.kind
                or (self.document_revision is not None and document.revision != self.document_revision)):
            return False
        profile = document.state.profile_states.get(self.spectrum_id)
        return (profile.processing.revision if profile else 0) == self.processing_revision

    def materialize(self, result: SmoothingResult) -> MaterializedSmoothing:
        return MaterializedSmoothing(self.method, self.input_digest, self.parameters, self.spectrum, result)

    def prepare_result(self, result):
        from vibrational_finder.plugin_host.background_history import MaterializedBackground
        if isinstance(result, BackgroundResult):
            material = MaterializedBackground(self.method, self.input_digest, self.parameters, replace(result))
            return ProcessingOperation(MATERIALIZED_BACKGROUND_OPERATION, materialized_background=material)
        return ProcessingOperation(MATERIALIZED_SMOOTHING_OPERATION, materialized_smoothing=self.materialize(result))

    def commit(self, controller, operation):
        apply = (controller.commit_materialized_background if operation.materialized_background is not None
                 else controller.commit_materialized_smoothing)
        return apply(self.spectrum_id, operation, preview=operation,
                     expected_processing_revision=self.processing_revision, expected_input_digest=self.input_digest)


@dataclass(frozen=True, slots=True)
class NumericalPreviewOutcome:
    request: NumericalPreviewRequest
    result: SmoothingResult | BandDetectionResult | BackgroundResult
    operation: ProcessingOperation | None = None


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
        values = request.parameters
        if request.method == ARPLS_METHOD:
            # Mode is provenance. The native solver takes only its numerical settings.
            values = {k: v for k, v in values.items() if k != "mode"}

        def calculate():
            return execute_numerical_method(
                request.slot, request.method, request.spectrum, values,
                releases=request.releases, kind=request.kind, cancelled=event.is_set if event is not None else None,
                processing=ProcessingStep(request.generation),
            )

        execution = run_core_task(calculate)
        operation = None
        if request.cursor is not None:
            operation = request.cursor.preview(lambda: request.prepare_result(execution.result),
                                               len(request.spectrum.x), request.processing_revision)
        return NumericalPreviewOutcome(request, execution.result, operation)
