"""Prepare, apply and undo the built-in background correction without a GUI."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.core.scientific_options import ARPLS_LOG10_LAMBDA, ARPLS_METHOD
from vibrational_finder.plugin_api.background import BASELINE_SLOT
from vibrational_finder.apps.numerical_processing_work import NumericalPreviewRequest, NumericalPreviewWork
from vibrational_finder.processing_state import MATERIALIZED_BACKGROUND_OPERATION, ProcessingOperation

if TYPE_CHECKING:
    from vibrational_finder.models import ObservedSpectrum
    from vibrational_finder.project_document import ProjectDocument


@dataclass(frozen=True, slots=True)
class BackgroundPreview:
    request: NumericalPreviewRequest
    operation: ProcessingOperation

    @property
    def material(self):
        return self.operation.materialized_background


def native_background_choice(power):
    if power is None:
        return ARPLS_METHOD, {"mode": "auto"}
    return ARPLS_METHOD, {"mode": "arpls", "log10_lambda": int(ARPLS_LOG10_LAMBDA.normalize(power))}


def run_background_preview(request: NumericalPreviewRequest) -> BackgroundPreview:
    """Run on a worker; no project or GUI object is needed for the computation."""
    checkpoint()
    result = NumericalPreviewWork.run(request)
    return BackgroundPreview(request, result.operation)


class BackgroundCommands:
    """Commands operating on the active trace of one project document."""

    def __init__(self, document: ProjectDocument) -> None:
        self.document = document

    def prepare_preview(self, *, log10_lambda: int | None = None) -> NumericalPreviewRequest:
        active = self.document.active_spectrum()
        if active is None:
            raise ValueError("Select a spectrum before previewing background correction.")
        method, parameters = native_background_choice(log10_lambda)
        return NumericalPreviewRequest.snapshot(self.document, active, BASELINE_SLOT, method, parameters)

    def is_current(self, request: NumericalPreviewRequest) -> bool:
        return request.current(self.document, self.document.active_spectrum())

    def apply(self, preview: BackgroundPreview) -> ObservedSpectrum:
        from vibrational_finder.processing_controller import SpectrumProcessingController

        request = preview.request
        if not self.is_current(request):
            raise ValueError("The spectrum or project changed. Preview the background again.")
        return request.commit(SpectrumProcessingController(self.document), preview.operation)

    def can_undo(self) -> bool:
        active_id = self.document.state.active_spectrum_key
        profile = self.document.state.profile_states.get(active_id) if active_id is not None else None
        operations = profile.processing.operations if profile is not None else ()
        return bool(operations and operations[-1].kind == MATERIALIZED_BACKGROUND_OPERATION)

    def undo(self) -> ObservedSpectrum:
        from vibrational_finder.processing_controller import SpectrumProcessingController

        active_id = self.document.state.active_spectrum_key
        if active_id is None or not self.can_undo():
            raise ValueError("No background correction is the last processing step for this spectrum.")
        return SpectrumProcessingController(self.document).undo(active_id)
