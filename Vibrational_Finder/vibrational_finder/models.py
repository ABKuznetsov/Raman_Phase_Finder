from __future__ import annotations

from dataclasses import dataclass, field
from math import isfinite

from vibrational_finder.core.models import CandidateRecord, MatchScore, SignalKind, SignalTrace
from vibrational_finder.core.models import SignalFeature as SignalFeature
from vibrational_finder.core.models import SpectralBand as SpectralBand
from vibrational_finder.core.release_identity import ReleaseIdentity
from vibrational_finder.project_series import new_project_object_id


@dataclass(slots=True)
class ObservedSpectrum(SignalTrace):
    id: str = field(default_factory=lambda: new_project_object_id("spectrum"))


@dataclass(slots=True)
class ReferenceBandSet:
    bands: list[SpectralBand] = field(default_factory=list)
    origin: str = "experimental"
    extraction_method: str = "scipy"
    processing_recipe: dict[str, str | float | int | bool] = field(default_factory=dict)


@dataclass(slots=True)
class ReferenceSpectrum(SignalTrace):
    record: CandidateRecord | None = None
    band_set: ReferenceBandSet | None = None
    card_payload: dict | None = field(default=None, repr=False, compare=False)


@dataclass(slots=True)
class CompoundCandidate(CandidateRecord):
    reference: ReferenceSpectrum | None = None
    band_set: ReferenceBandSet | None = None
    card_payload: dict | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class PluginMatchRank:
    release: ReleaseIdentity
    score: float
    # Bias, position, coverage, matched fraction, in that order.
    coefficients: tuple[float, float, float, float]

    def __post_init__(self) -> None:
        if (
            type(self.score) not in (int, float) or not -40 <= self.score <= 40 or not isfinite(self.score)
            or len(self.coefficients) != 4
            or any(type(value) not in (int, float) or not -10 <= value <= 10 for value in self.coefficients)
        ):
            raise ValueError("Invalid saved Match ranking.")


@dataclass(slots=True)
class VibrationalMatchResult:
    candidate: CompoundCandidate
    score: MatchScore
    observed_bands: list[SpectralBand] = field(default_factory=list)
    reference_bands: list[SpectralBand] = field(default_factory=list)
    unassigned_bands: list[SpectralBand] = field(default_factory=list)
    aligned_reference: ReferenceSpectrum | None = None
    # (reference_bands index, measured peak position); None denotes old or unscored results.
    matched_peak_pairs: list[tuple[int, float]] | None = None
    match_rank: PluginMatchRank | None = None
    score_terms: tuple[tuple[str, float], ...] = ()
    selection_origin: str = ""


@dataclass(slots=True)
class CompoundSpectrumSet:
    key: str
    source: str
    entry_id: str
    name: str = ""
    formula: str = ""
    mineral: str = ""
    space_group: str = ""
    references: dict[SignalKind, ReferenceSpectrum] = field(default_factory=dict)
    metadata: dict[str, str] = field(default_factory=dict)

    @property
    def raman_available(self) -> bool:
        return SignalKind.RAMAN in self.references

    @property
    def ftir_available(self) -> bool:
        return SignalKind.FTIR in self.references


@dataclass(slots=True)
class CombinedVibrationalMatchResult:
    compound: CompoundSpectrumSet
    combined_score: float
    raman: VibrationalMatchResult | None = None
    ftir: VibrationalMatchResult | None = None


def spectrum_kind(value: str | SignalKind | None) -> SignalKind:
    if isinstance(value, SignalKind):
        return value
    text = (value or "").strip().lower()
    if text in {"raman", "r"}:
        return SignalKind.RAMAN
    if text in {"ftir", "ir", "infrared"}:
        return SignalKind.FTIR
    return SignalKind.UNKNOWN
