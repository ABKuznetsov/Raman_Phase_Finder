"""Requests and results shared with scientific search implementations."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from vibrational_finder.models import ObservedSpectrum, VibrationalMatchResult

from .gain_types import RamanPeakPriority
from .models import CandidateRecord, SignalKind, SignalTrace, SpectralBand
from .release_identity import ReleaseIdentity
from .scientific_options import MatchingOptions


@dataclass(slots=True)
class CandidateSearchOptions:
    auto_match: bool = False
    shortlist_per_source: int = 80
    fallback_limit: int = 80
    candidate_gate: Callable[[CandidateRecord], bool] | None = None
    matching_options: MatchingOptions = field(default_factory=MatchingOptions)
    primary_raman: bool = False
    refine_raman_profiles: bool = True
    peak_priority: RamanPeakPriority = RamanPeakPriority.OFF
    match_ranker: ReleaseIdentity | None = None
    accepted_profiles: tuple[SignalTrace, ...] = ()
    gain_median: bool | None = None

    def selected_match_ranker(self, kind: SignalKind) -> ReleaseIdentity | None:
        if kind == SignalKind.RAMAN and self.primary_raman and self.auto_match and not self.matching_options.position_only:
            return self.match_ranker
        return None


@dataclass(slots=True)
class CandidateSearchResult:
    matches: list[VibrationalMatchResult] = field(default_factory=list)
    observed_bands: list[SpectralBand] = field(default_factory=list)
    shortlist_records: list[CandidateRecord] = field(default_factory=list)
    source_failures: dict[str, str] = field(default_factory=dict)
    scanned_records: int | None = None
    unreadable_records: int = 0
    retry_without_median: bool = False


@dataclass(frozen=True, slots=True)
class ProfileResidualFit:
    candidate_keys: tuple[str, ...]
    coefficients: tuple[float, ...]
    reconstruction: tuple[float, ...]
    residual: ObservedSpectrum
    explained_fraction: float
