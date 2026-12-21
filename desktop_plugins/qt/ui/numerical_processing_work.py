"""Detached, cancellable smoothing and measured-band preview work."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from vibrational_finder.cancellation import current_cancel_event
from vibrational_finder.core.models import SignalKind
from vibrational_finder.core.task_runtime import run_core_task
from vibrational_finder.models import SpectralBand
from vibrational_finder.plugin_api.background import MethodRef, Scalar, SpectrumView
from vibrational_finder.plugin_api.processing import (
    BandDetectionResult, SmoothingResult,
)
from vibrational_finder.plugin_host.numerical_methods import execute_numerical_method

if TYPE_CHECKING:
    from vibrational_finder.plugin_host.background_releases import BackgroundReleases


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


@dataclass(frozen=True, slots=True)
class NumericalPreviewOutcome:
    request: NumericalPreviewRequest
    result: SmoothingResult | BandDetectionResult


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

    def run(self, request: NumericalPreviewRequest) -> NumericalPreviewOutcome:
        event = current_cancel_event.get()

        def calculate():
            return execute_numerical_method(
                request.slot, request.method, request.spectrum, request.parameters,
                releases=request.releases, kind=request.kind, cancelled=event.is_set if event is not None else None,
            )

        execution = run_core_task(calculate)
        return NumericalPreviewOutcome(request, execution.result)
