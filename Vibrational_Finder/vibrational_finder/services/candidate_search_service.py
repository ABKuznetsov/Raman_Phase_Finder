from __future__ import annotations

from vibrational_finder.core.axis_units import require_shift

from collections.abc import Iterable
from dataclasses import replace
from typing import Protocol

from vibrational_finder.core.data_sources import SourceQuery
from vibrational_finder.cancellation import JobCancelled, checkpoint
from vibrational_finder.core.models import CandidateRecord, SignalKind
from vibrational_finder.core.scientific_options import BandDetectionOptions, PreprocessingOptions
from vibrational_finder.core.search_types import CandidateSearchOptions, CandidateSearchResult
from vibrational_finder.band_detection import detect_bands, detect_project_bands
from vibrational_finder.matching import rank_candidates
from vibrational_finder.models import (
    CompoundCandidate, ObservedSpectrum, PluginMatchRank, ReferenceSpectrum, SpectralBand,
)
from vibrational_finder.plugins.local_match_model import MatchFeatures
from vibrational_finder.plugins.match_ranker import local_match_rankers
from vibrational_finder.preprocessing import preprocess_spectrum
from vibrational_finder.services.primary_raman_search import rank_raman_index
from vibrational_finder.services.staged_search import ReferenceSearchSource, StagedReferenceSearchService


class CandidateLoadingSource(Protocol):
    name: str

    def search(self, query: SourceQuery) -> list[CandidateRecord]:
        ...

    def load_spectrum(self, candidate: CandidateRecord) -> ReferenceSpectrum:
        ...


class CandidateSearchService:
    """Search references and rank candidates without coupling the workflow to the GUI."""

    def __init__(self, sources: Iterable[ReferenceSearchSource]) -> None:
        self.sources = list(sources)

    def search(
        self,
        query: SourceQuery,
        observed: ObservedSpectrum,
        options: CandidateSearchOptions | None = None,
        *,
        observed_bands: list[SpectralBand] | None = None,
        prefilter_bands: list[SpectralBand] | None = None,
        generation: object = None,
    ) -> CandidateSearchResult:
        checkpoint()
        require_shift(observed.x_unit)
        options = options or CandidateSearchOptions()
        matching = options.matching_options
        for_gain = matching.position_only
        if (options.primary_raman or for_gain) and options.auto_match and observed.kind == SignalKind.RAMAN:
            identity = options.selected_match_ranker(observed.kind)
            model = local_match_rankers().resolve(identity) if identity is not None else None
            if observed_bands is None or (not for_gain and not observed_bands):
                detection = matching.band_detection or BandDetectionOptions(
                    backend="scipy", min_prominence=0.04, min_width_cm1=2.0,
                )
                # Use a baseline-corrected copy for primary Match. Smoothing
                # can blur close or narrow Raman bands, and is not part of this recipe.
                preprocessing = (matching.preprocessing if for_gain
                                 else PreprocessingOptions(baseline_method="arpls"))
                processed = preprocess_spectrum(observed, preprocessing, generation=generation)
                observed_bands = detect_project_bands(processed, detection, generation, preprocessing)
            ranked = rank_raman_index(
                self.sources, query, observed, observed_bands, limit=options.shortlist_per_source,
                max_shift=matching.max_shift_cm1, refine_profiles=options.refine_raman_profiles,
                candidate_gate=options.candidate_gate, for_gain=for_gain, gain_window=matching.gain_window,
                shift_step=matching.shift_step_cm1, peak_priority=options.peak_priority,
            )
            if identity is not None and model is not None:
                # The provider sees only three bounded numbers per shortlisted card.
                reranked = []
                for result in ranked.matches:
                    checkpoint()
                    score = result.score
                    features = MatchFeatures(
                        position=min(1., max(0., score.position / 100)),
                        coverage=min(1., max(0., score.coverage / 100)),
                        matched_fraction=min(1., max(0., score.matched_features / max(1, score.total_features))),
                    )
                    rank = PluginMatchRank(identity, model.score(features), (model.bias, *model.weights))
                    reranked.append((rank.score, replace(result, match_rank=rank)))
                reranked.sort(key=lambda item: item[0], reverse=True)
                ranked.matches = [result for _, result in reranked]
                record_order = {item.candidate.key: i for i, item in enumerate(ranked.matches)}
                ranked.records.sort(key=lambda record: record_order.get(record.key, len(record_order)))
            return CandidateSearchResult(ranked.matches, observed_bands, ranked.records, ranked.failures,
                                         ranked.scanned, ranked.unreadable)
        observed_processed = preprocess_spectrum(observed, matching.preprocessing, generation=generation)
        observed_bands = observed_bands or detect_project_bands(
            observed_processed, matching.band_detection, generation, matching.preprocessing,
        )
        prefilter_bands = prefilter_bands or detect_bands(
            observed,
            BandDetectionOptions(min_prominence=0.04, max_bands=60, backend="auto", fit_peaks=False),
        )
        if options.auto_match:
            result = StagedReferenceSearchService(self.sources).search_and_rank(
                query,
                observed,
                observed_bands=observed_bands,
                observed_processed=observed_processed,
                matching_options=options.matching_options,
                shortlist_per_source=options.shortlist_per_source,
                fallback_limit=options.fallback_limit,
                candidate_gate=options.candidate_gate,
            )
            return CandidateSearchResult(
                matches=result.matches,
                observed_bands=result.observed_bands,
                shortlist_records=result.shortlist_records,
                source_failures=result.source_failures,
            )
        candidates, source_failures = self._load_manual_candidates(
            query,
            observed,
            prefilter_bands,
            limit=options.fallback_limit,
        )
        if options.candidate_gate is not None:
            candidates = [candidate for candidate in candidates if options.candidate_gate(candidate)]
        return CandidateSearchResult(
            matches=rank_candidates(
                observed,
                candidates,
                options.matching_options,
                observed_processed=observed_processed,
                observed_bands=observed_bands,
            ),
            observed_bands=observed_bands,
            source_failures=source_failures,
        )

    def _load_manual_candidates(
        self,
        query: SourceQuery,
        observed: ObservedSpectrum,
        observed_bands: list[SpectralBand],
        *,
        limit: int,
    ) -> tuple[list[CompoundCandidate], dict[str, str]]:
        candidates: list[CompoundCandidate] = []
        failures: dict[str, str] = {}
        for source in self.sources:
            checkpoint()
            try:
                load_candidates = getattr(source, "load_candidates", None)
                if callable(load_candidates):
                    candidates.extend(self._call_load_candidates(load_candidates, query, observed, observed_bands, limit))
                    continue
                candidates.extend(self._load_records(source, query, limit))
            except JobCancelled:
                raise
            except Exception as exc:
                name = str(getattr(source, "name", type(source).__name__))
                failures[name] = f"{type(exc).__name__}: {exc}"
        return candidates, failures

    @staticmethod
    def _call_load_candidates(
        load_candidates,
        query: SourceQuery,
        observed: ObservedSpectrum,
        observed_bands: list[SpectralBand],
        limit: int,
    ) -> list[CompoundCandidate]:
        attempts = (
            lambda: load_candidates(query, observed=observed, observed_bands=observed_bands, limit=limit),
            lambda: load_candidates(query, observed=observed, observed_bands=observed_bands),
            lambda: load_candidates(query),
        )
        for attempt in attempts:
            try:
                return list(attempt())
            except TypeError:
                continue
        return []

    @staticmethod
    def _load_records(source, query: SourceQuery, limit: int) -> list[CompoundCandidate]:
        candidates: list[CompoundCandidate] = []
        for record in list(source.search(query))[:limit]:
            checkpoint()
            try:
                reference = source.load_spectrum(record)
            except Exception:
                continue
            candidates.append(
                CompoundCandidate(
                    key=record.key,
                    source=record.source,
                    entry_id=record.entry_id,
                    name=record.name,
                    formula=record.formula,
                    kind=record.kind,
                    metadata=dict(record.metadata),
                    reference=reference if reference.x and reference.y else None,
                    band_set=reference.band_set,
                    card_payload=reference.card_payload,
                )
            )
        return candidates
