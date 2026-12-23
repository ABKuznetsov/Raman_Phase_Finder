"""Compose built-in and approved external methods before any Match score."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from vibrational_finder.core.incremental_processing import ProcessingStep
from vibrational_finder.plugin_api.analysis import EvidenceBand, MatchRequest
from vibrational_finder.plugin_api.background import BASELINE_SLOT, BackgroundResult, MethodRef, SpectrumView
from vibrational_finder.plugin_api.common import Parameters, freeze_parameters
from vibrational_finder.plugin_api.data import ReferenceCard
from vibrational_finder.plugin_api.processing import (
    BAND_DETECTION_SLOT, SMOOTHING_SLOT, BandDetectionResult, SmoothingResult,
)
from vibrational_finder.plugin_host.numerical_methods import check_method_cancelled, execute_numerical_method

if TYPE_CHECKING:
    from vibrational_finder.plugin_host.background_releases import BackgroundReleases


@dataclass(frozen=True, slots=True)
class ProcessingCall:
    method: MethodRef
    parameters: Parameters = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "parameters", freeze_parameters(self.parameters))


@dataclass(frozen=True, slots=True)
class PreparedMatchInputs:
    request: MatchRequest
    processing: tuple[ProcessingCall, ...]
    baseline_corrected: SpectrumView | None = None


def prepare_match_inputs(
    observed: SpectrumView, references: Iterable[ReferenceCard], *,
    releases: BackgroundReleases | None = None,
    baseline: ProcessingCall | None = None,
    smoothing: ProcessingCall | None = None,
    band_detection: ProcessingCall | None = None,
    parameters: Parameters | None = None,
    limit: int | None = None,
    cancelled: Callable[[], bool] | None = None,
    generation: object = None,
) -> PreparedMatchInputs:
    """Provide one immutable batch to a scorer, without selecting or running that scorer."""
    check_method_cancelled(cancelled)
    cards = tuple(references)
    if any(not isinstance(card, ReferenceCard) for card in cards) or len({card.key for card in cards}) != len(cards):
        raise ValueError("Match inputs need reference cards with unique keys.")
    if limit is not None and (type(limit) is not int or limit < 1):
        raise ValueError("The Match result limit must be a positive integer.")
    chain = []
    analysis_trace = observed
    baseline_corrected = None
    evidence = None
    processing = ProcessingStep(generation)
    if baseline is not None:
        step = execute_numerical_method(
            BASELINE_SLOT, baseline.method, observed, baseline.parameters, releases=releases, cancelled=cancelled,
            processing=processing,
        )
        if not isinstance(step.result, BackgroundResult) or step.result.input != observed:
            raise ValueError("The selected background method did not return a result for this spectrum.")
        analysis_trace = baseline_corrected = step.processed
        processing = processing.then("corrected")
        chain.append(ProcessingCall(baseline.method, step.parameters))
    if smoothing is not None:
        step = execute_numerical_method(
            SMOOTHING_SLOT, smoothing.method, analysis_trace, smoothing.parameters, releases=releases, cancelled=cancelled,
            processing=processing,
        )
        if not isinstance(step.result, SmoothingResult):
            raise ValueError("The selected smoothing method did not return a spectrum.")
        analysis_trace = step.processed
        processing = processing.then("smoothed")
        chain.append(ProcessingCall(smoothing.method, step.parameters))
    if band_detection is not None:
        step = execute_numerical_method(
            BAND_DETECTION_SLOT, band_detection.method, analysis_trace, band_detection.parameters,
            releases=releases, cancelled=cancelled, processing=processing,
        )
        if not isinstance(step.result, BandDetectionResult):
            raise ValueError("The selected detector did not return measured bands.")
        bands = step.result.bands
        if band_detection.method.digest is None:
            # The existing native detector reports relative intensity and
            # prominence. Match expects the trace's units, so send positions
            # and widths rather than relabeling these normalized scores.
            bands = tuple(replace(band, intensity=None, prominence=None) for band in bands)
        evidence = tuple(EvidenceBand(f"band-{i}", band, band.confidence, band.prominence)
                         for i, band in enumerate(bands, 1))
        chain.append(ProcessingCall(band_detection.method, step.parameters))
    check_method_cancelled(cancelled)
    if releases is not None:
        for call in chain:
            if call.method.digest is not None:
                # If an update/revoke landed mid-chain, never swap in another method.
                releases.resolve(call.method)
    return PreparedMatchInputs(
        MatchRequest(analysis_trace, cards, parameters or {}, observed_bands=evidence, limit=limit),
        tuple(chain),
        baseline_corrected,
    )
