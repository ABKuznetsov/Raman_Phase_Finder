"""Snapshots and bounded, session-only preparation of automatic Raman Gain."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from math import isfinite
from threading import Lock

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.core.axis_units import axis_unit, require_shift
from vibrational_finder.core.models import MatchScore, SignalKind
from vibrational_finder.core.search_types import CandidateSearchOptions, CandidateSearchResult
from vibrational_finder.core.task_runtime import run_core_task
from vibrational_finder.models import ObservedSpectrum, SpectralBand, VibrationalMatchResult
from vibrational_finder.processing_state import MATERIALIZED_BACKGROUND_OPERATION
from vibrational_finder.profile_state import SpectrumProfileState
from vibrational_finder.raman_gain import GainMatch, GainWindow, compare_raman_bands
from vibrational_finder.unassigned_bands import copy_spectral_bands, raman_gain_evidence


@dataclass(frozen=True, slots=True)
class GainCacheKey:
    spectrum_id: str
    processing_revision: int
    phases: tuple[tuple[str, float, tuple[float, ...], int | None], ...]
    background_corrected: bool = False


@dataclass(frozen=True, slots=True)
class GainInput:
    key: GainCacheKey
    spectrum: ObservedSpectrum
    accepted: tuple[VibrationalMatchResult, ...]
    prepared: GainEvidence | None = None


def snapshot_gain(profile: SpectrumProfileState | None) -> GainInput | None:
    if profile is None or not profile.selected_results:
        return None
    spectrum = profile.spectrum
    if spectrum is None or spectrum.kind != SignalKind.RAMAN:
        return None
    if axis_unit(spectrum.x_unit) != "cm-1" or any(
        item.candidate.reference is not None and axis_unit(item.candidate.reference.x_unit) != "cm-1"
        for item in profile.selected_results
    ):
        return None
    if (saved := profile.saved_gain) is not None:
        key = GainCacheKey(spectrum.id, profile.processing.revision, ())
        evidence = GainEvidence(tuple(copy_spectral_bands(saved.bands)), saved.window, saved.available)
        return GainInput(key, replace(spectrum, x=spectrum.x.copy(), y=spectrum.y.copy()), (), evidence)
    phases = []
    definitions = []
    for result in profile.selected_results:
        candidate = result.candidate
        reference = candidate.reference
        bands = result.reference_bands or (candidate.band_set.bands if candidate.band_set else [])
        if not bands and reference is not None and reference.band_set is not None:
            bands = reference.band_set.bands
        shift = float(result.score.x_shift)
        definitions.append((candidate.key, shift, tuple(band.position for band in bands if isfinite(band.position)),
                            id(reference) if reference is not None and not bands else None))
        fallback = (replace(reference, x=list(reference.x), y=list(reference.y), band_set=None)
                    if reference is not None and not bands else None)
        phases.append(VibrationalMatchResult(
            candidate=replace(candidate, reference=fallback, band_set=None),
            score=MatchScore(x_shift=shift), reference_bands=copy_spectral_bands(bands),
        ))
    background_corrected = any(
        op.kind in {"background", MATERIALIZED_BACKGROUND_OPERATION} for op in profile.processing.operations
    )
    key = GainCacheKey(spectrum.id, profile.processing.revision, tuple(definitions), background_corrected)
    return GainInput(key, replace(spectrum, x=list(spectrum.x), y=list(spectrum.y)), tuple(phases))


@dataclass(frozen=True, slots=True)
class GainEvidence:
    bands: tuple[SpectralBand, ...]
    window: GainWindow
    available: bool = True
    use_median: bool | None = None


def _detect(work: GainInput, median: bool | None) -> GainEvidence:
    result = raman_gain_evidence(
        work.spectrum, list(work.accepted), background_corrected=work.key.background_corrected,
        use_median=median is not False,
    )
    if result is None:
        return GainEvidence((), GainWindow(), False)
    return GainEvidence(tuple(result[0]), result[1], use_median=median)


def automatic_gain(row: VibrationalMatchResult) -> bool:
    """Reserve rows remain selectable, but are never automatic identifications."""
    return not dict(row.score_terms).get("extended", False)


def configure_gain(options: CandidateSearchOptions,
                   selected: Sequence[VibrationalMatchResult]) -> CandidateSearchOptions:
    """Apply the same exclusions and reference profiles to desktop and CLI."""
    keys = {row.candidate.key for row in selected}
    names = {row.candidate.name.strip().casefold() for row in selected if row.candidate.name}
    gate = options.candidate_gate

    def allowed(card):
        return (card.key not in keys and (not card.name or card.name.strip().casefold() not in names)
                and (gate is None or gate(card)))

    profiles = []
    for row in selected:
        ref = row.candidate.reference
        if ref is None or len(ref.x) < 15:
            profiles.clear()
            break
        profiles.append(replace(ref, name=row.candidate.name or ref.name,
                                band_set=row.candidate.band_set or ref.band_set))
    return replace(options, candidate_gate=allowed, accepted_profiles=tuple(profiles),
                   matching_options=replace(options.matching_options, position_only=True))


def run_gain(work: GainInput, evidence: GainEvidence, options: CandidateSearchOptions,
             execute: Callable[[CandidateSearchOptions, tuple[SpectralBand, ...]], CandidateSearchResult],
             ) -> tuple[CandidateSearchOptions, GainEvidence, CandidateSearchResult]:
    """At most one retry, before A6, with the original trace and the same locked phase."""
    while True:
        checkpoint()
        if not evidence.available:
            raise ValueError("Stable Raman bands could not be evaluated for the accepted references")
        configured = replace(options, gain_median=evidence.use_median,
                             matching_options=replace(options.matching_options, gain_window=evidence.window))
        result = execute(configured, evidence.bands) if evidence.bands else CandidateSearchResult()
        if not (evidence.use_median and result.retry_without_median and not result.source_failures):
            return configured, evidence, result
        evidence = _detect(work, False)


class GainEvidenceCache:
    def __init__(self, max_entries: int = 12) -> None:
        self._entries: OrderedDict[GainCacheKey, GainEvidence] = OrderedDict()
        self._max_entries = max_entries
        self._lock = Lock()

    def lookup(self, work: GainInput) -> GainEvidence | None:
        with self._lock:
            value = self._entries.get(work.key)
            if value is not None:
                self._entries.move_to_end(work.key)
            return value

    def prepare(self, work: GainInput) -> GainEvidence:
        checkpoint()
        require_shift(work.spectrum.x_unit)
        if work.prepared is not None:
            return work.prepared
        cached = self.lookup(work)
        if cached is not None:
            return cached
        median = None
        if len(work.accepted) == 1:
            from vibrational_finder.services.phase_deconvolution import use_gain_median
            median = use_gain_median(work.spectrum, background_corrected=work.key.background_corrected)
        value = _detect(work, median)
        if median and value.available and not value.bands:
            value = _detect(work, False)
        with self._lock:
            self._entries[work.key] = value
            self._entries.move_to_end(work.key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)
        checkpoint()
        return value


@dataclass(frozen=True, slots=True)
class GainTableRequest:
    input: GainInput
    references: tuple[tuple[str, tuple[SpectralBand, ...]], ...] = ()


@dataclass(frozen=True, slots=True)
class GainTableOutcome:
    request: GainTableRequest
    evidence: GainEvidence
    matches: dict[str, GainMatch]


class GainTableController:
    def __init__(self, cache: GainEvidenceCache, apply: Callable[[GainTableOutcome], bool]) -> None:
        self._cache = cache
        self.apply_if_current = apply

    def run(self, request: GainTableRequest) -> GainTableOutcome:
        return run_core_task(lambda: self._run(request))

    def _run(self, request: GainTableRequest) -> GainTableOutcome:
        evidence = self._cache.prepare(request.input)
        matches: dict[str, GainMatch] = {}
        if evidence.bands:
            for key, bands in request.references:
                checkpoint()
                matches[key] = compare_raman_bands(
                    evidence.bands, bands,
                    window=evidence.window, use_evidence_confidence=True,
                )
        return GainTableOutcome(request, evidence, matches)
