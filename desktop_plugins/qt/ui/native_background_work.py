"""Detached work for the main window's preview-and-Apply Background lane."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from vibrational_finder.cancellation import current_cancel_event
from vibrational_finder.plugin_api.background import BackgroundResult, MethodRef, Scalar, SpectrumView, normalize_parameters
from vibrational_finder.services.core_background import prepare_arpls_background

if TYPE_CHECKING:
    from vibrational_finder.plugin_host.background_releases import BackgroundReleases


@dataclass(frozen=True, slots=True)
class NativeBackgroundRequest:
    document_id: int
    project_id: int
    generation: object
    spectrum_id: str
    processing_revision: int
    input_digest: str
    spectrum: SpectrumView
    method: MethodRef
    parameters: Mapping[str, Scalar]
    releases: BackgroundReleases | None = None


@dataclass(frozen=True, slots=True)
class NativeBackgroundOutcome:
    request: NativeBackgroundRequest
    result: BackgroundResult


class NativeBackgroundWork:
    def __init__(self, apply: Callable[[NativeBackgroundOutcome], bool]) -> None:
        self.apply_if_current = apply

    def run(self, request: NativeBackgroundRequest) -> NativeBackgroundOutcome:
        if request.releases is None:
            result = prepare_arpls_background(
                request.spectrum, request.parameters, generation=request.generation, spectrum_id=request.spectrum_id,
                processing_revision=request.processing_revision,
            )
        else:
            # Resolve here, after the job reaches the lane, so a queued request
            # does not execute a release that was revoked or replaced meanwhile.
            release = request.releases.resolve(request.method)
            parameters = normalize_parameters(release.spec.parameters, request.parameters)
            event = current_cancel_event.get()
            entrypoint = getattr(release.spec, "entrypoint", None)
            result = request.releases.runner.run(
                release.source, request.spectrum, parameters, cancelled=event.is_set if event is not None else None,
                **({"entrypoint": entrypoint} if entrypoint is not None else {}),
            )
        if result.input != request.spectrum:
            raise ValueError("The background result was calculated for a different spectrum.")
        return NativeBackgroundOutcome(request, result)
