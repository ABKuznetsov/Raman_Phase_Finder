"""V1 search stages for explicitly trusted, in-process scientific plugins."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, TYPE_CHECKING

if TYPE_CHECKING:
    from vibrational_finder.core.search_types import CandidateSearchOptions, CandidateSearchResult
    from vibrational_finder.core.data_sources import SourceQuery
    from vibrational_finder.models import ObservedSpectrum, SpectralBand, VibrationalMatchResult


@dataclass(frozen=True)
class GainFeatures:
    partial: float
    local: float
    coverage: float
    effective_bands: float
    absent: float


class PeakDetector(Protocol):
    def detect(self, observed: ObservedSpectrum) -> list[SpectralBand]: ...


class CandidateRetriever(Protocol):
    def retrieve(self, axis: tuple[float, ...], signal: tuple[float, ...], fixed: tuple[float, ...],
                 profiles: dict[str, tuple[float, ...]]) -> list[str]: ...


class CandidateRanker(Protocol):
    def score(self, features: GainFeatures) -> float: ...


class ProfileFitter(Protocol):
    def fit(self, observed: ObservedSpectrum, options: CandidateSearchOptions,
            candidate: VibrationalMatchResult) -> GainFeatures: ...


class CandidateValidator(Protocol):
    def accept(self, features: GainFeatures) -> bool: ...


class SearchEngine(Protocol):
    def search(self, sources: tuple, query: SourceQuery, observed: ObservedSpectrum,
               options: CandidateSearchOptions, observed_bands: list[SpectralBand] | None) -> CandidateSearchResult: ...


STAGES = {
    "search.detector": (PeakDetector, "detect"),
    "search.retriever": (CandidateRetriever, "retrieve"),
    "search.ranker": (CandidateRanker, "score"),
    "search.fitter": (ProfileFitter, "fit"),
    "search.validator": (CandidateValidator, "accept"),
    "search.engine": (SearchEngine, "search"),
}


def providers(registry, active):
    selected = {}
    for slot, (_, method) in STAGES.items():
        entries = [entry for entry in registry.contributions(slot) if active(entry)]
        if not entries:
            continue
        if len(entries) != 1:
            raise ValueError(f"Multiple active providers for {slot}")
        selected[slot] = getattr(entries[0].contribution.implementation, method)
    return selected
