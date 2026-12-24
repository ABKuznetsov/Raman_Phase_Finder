"""Prepare, apply and undo the built-in background correction without a GUI."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.core.scientific_options import ARPLS_LOG10_LAMBDA, ARPLS_METHOD
from vibrational_finder.plugin_api.background import SpectrumView
from vibrational_finder.plugin_host.background_history import (
    background_input_digest, spectrum_view_for_background,
)
from vibrational_finder.processing_state import MATERIALIZED_BACKGROUND_OPERATION, ProcessingOperation
from vibrational_finder.services.core_background import prepare_background
from vibrational_finder.core.recipe_history import cursor_for

if TYPE_CHECKING:
    from vibrational_finder.models import ObservedSpectrum
    from vibrational_finder.project_document import ProjectDocument


@dataclass(frozen=True, slots=True)
class BackgroundPreviewRequest:
    generation: object
    spectrum_id: str
    processing_revision: int
    spectrum: SpectrumView
    log10_lambda: int | None
    cursor: object
    input_digest: str


@dataclass(frozen=True, slots=True)
class BackgroundPreview:
    request: BackgroundPreviewRequest
    operation: ProcessingOperation

    @property
    def material(self):
        return self.operation.materialized_background


def run_background_preview(request: BackgroundPreviewRequest) -> BackgroundPreview:
    """Run on a worker; no project or GUI object is needed for the computation."""
    checkpoint()
    power = request.log10_lambda
    parameters = {"mode": "auto"} if power is None else {"mode": "arpls", "log10_lambda": power}
    result = prepare_background(request, ARPLS_METHOD, parameters)
    return BackgroundPreview(request, result.operation)


class BackgroundCommands:
    """Commands operating on the active trace of one project document."""

    def __init__(self, document: ProjectDocument) -> None:
        self.document = document

    def prepare_preview(self, *, log10_lambda: int | None = None) -> BackgroundPreviewRequest:
        active = self.document.active_spectrum()
        if active is None:
            raise ValueError("Select a spectrum before previewing background correction.")
        if log10_lambda is not None:
            log10_lambda = int(ARPLS_LOG10_LAMBDA.normalize(log10_lambda))
        view = spectrum_view_for_background(active)
        return BackgroundPreviewRequest(
            self.document._generation, active.id, self._processing_revision(active.id),
            view, log10_lambda, cursor_for(self.document, active.id), background_input_digest(view),
        )

    def is_current(self, request: BackgroundPreviewRequest) -> bool:
        """Check document and selection; Apply also verifies the exact input digest."""
        active = self.document.active_spectrum()
        return (request.generation is self.document._generation
                and active is not None and active.id == request.spectrum_id
                and self._processing_revision(active.id) == request.processing_revision)

    def apply(self, preview: BackgroundPreview) -> ObservedSpectrum:
        from vibrational_finder.processing_controller import SpectrumProcessingController

        request = preview.request
        if not self.is_current(request):
            raise ValueError("The spectrum or project changed. Preview the background again.")
        return SpectrumProcessingController(self.document).commit_materialized_background(
            request.spectrum_id,
            preview.operation, preview=preview.operation,
            expected_processing_revision=request.processing_revision,
            expected_input_digest=preview.material.input_digest,
        )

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

    def _processing_revision(self, spectrum_id: str) -> int:
        profile = self.document.state.profile_states.get(spectrum_id)
        return profile.processing.revision if profile is not None else 0
