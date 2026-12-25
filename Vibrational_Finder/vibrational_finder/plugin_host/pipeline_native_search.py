"""Adapt detached workflow evidence to the stock Raman position scorers."""

from __future__ import annotations

from dataclasses import dataclass, replace
from math import floor, isfinite
from numbers import Real
from typing import TYPE_CHECKING

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.core.gain_types import GainWindow
from vibrational_finder.core.models import CandidateRecord, SignalKind, SignalTrace, SpectralBand
from vibrational_finder.metadata import METHOD_VERSION
from vibrational_finder.plugin_api.analysis import (
    BandAlignment, CoordinateRange, EvidenceBand, GainCandidate, GainRequest, GainResult,
    MatchRequest, MatchResult, ScoredReference, ScoreScale, SkippedReference,
)
from vibrational_finder.plugin_api.artifacts import MAX_BANDS, MAX_REFERENCE_BANDS, MAX_REFERENCES
from vibrational_finder.plugin_api.background import MethodRef, ParameterSpec, normalize_parameters
from vibrational_finder.plugin_api.common import BandView, Parameters, freeze_parameters
from vibrational_finder.plugin_api.data import ReferenceCard, ReferenceKey, ReferenceLine

if TYPE_CHECKING:
    from vibrational_finder.core.data_sources import SourceQuery
    from vibrational_finder.models import ReferenceSpectrum


NATIVE_MATCH_METHOD = MethodRef("raman", "raman.match.default", METHOD_VERSION, None)
NATIVE_GAIN_METHOD = MethodRef("raman", "raman.gain.default", METHOD_VERSION, None)
_MATCH_SCALE = ScoreScale("Raman fingerprint match", "points")
_GAIN_SCALE = ScoreScale("Incremental Raman evidence", "points")
_MAX_SHIFT = ParameterSpec("max_shift_cm1", "Maximum shift (cm⁻¹)", "number", 8.0, 0.0, 20.0, 0.5)
_GAIN_STEP = ParameterSpec("shift_step_cm1", "Shift step (cm⁻¹)", "number", 1.0, 0.5, 20.0, 0.5)
# The stock primary ranker uses this fixed step for line-only reference cards.
_MATCH_STEP = 2.0
_MAX_ASSIGNMENT_CELLS = 20_000_000


def normalize_native_match_parameters(parameters: Parameters) -> Parameters:
    return freeze_parameters(normalize_parameters((_MAX_SHIFT,), parameters))


def normalize_native_gain_parameters(parameters: Parameters) -> Parameters:
    return freeze_parameters(normalize_parameters((_MAX_SHIFT, _GAIN_STEP), parameters))


def _number(value: object, *, lower: float | None = None, upper: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError("Band or coordinate data must be finite numbers.")
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError("Band or coordinate data must be finite numbers.") from exc
    if not isfinite(number) or (lower is not None and number < lower) or (upper is not None and number > upper):
        raise ValueError("Band or coordinate data are outside their permitted range.")
    return number


def _require_raman_units(unit: str) -> None:
    from vibrational_finder.services.reference_card_io import is_raman_shift_unit

    if not is_raman_shift_unit(unit):
        raise ValueError("Native Raman Match and Gain require a Raman-shift axis in cm⁻¹.")


def _spectral_band(view: BandView, *, confidence: float = 1.0, prominence: float = 0.0) -> SpectralBand:
    if not isinstance(view, BandView):
        raise ValueError("Scoring requires typed band evidence.")
    return SpectralBand(
        _number(view.position), 0.0, _number(view.width, lower=0.0) if view.width is not None else 0.0,
        prominence=prominence, confidence=confidence,
    )


def _evidence_bands(evidence: tuple[EvidenceBand, ...]) -> list[SpectralBand]:
    if not isinstance(evidence, tuple) or len(evidence) > MAX_BANDS:
        raise ValueError(f"Native search supports at most {MAX_BANDS} measured bands.")
    result = []
    seen = set()
    for item in evidence:
        if (not isinstance(item, EvidenceBand) or not isinstance(item.band, BandView)
                or not isinstance(item.id, str) or not item.id.strip() or item.id in seen):
            raise ValueError("Scoring requires typed evidence bands with unique IDs.")
        seen.add(item.id)
        confidence = item.confidence if item.confidence is not None else item.band.confidence
        prominence = item.prominence if item.prominence is not None else item.band.prominence
        result.append(_spectral_band(
            item.band,
            confidence=_number(confidence, lower=0.0, upper=1.0) if confidence is not None else 1.0,
            prominence=_number(prominence, lower=0.0) if prominence is not None else 0.0,
        ))
    return result


@dataclass(frozen=True, slots=True)
class _LineCard:
    key: ReferenceKey
    views: tuple[BandView, ...]
    bands: list[SpectralBand]


def _line_cards(
    references: tuple[ReferenceCard, ...], *, accepted: frozenset[ReferenceKey] = frozenset(),
    has_evidence: bool,
) -> tuple[list[_LineCard], tuple[SkippedReference, ...]]:
    if not isinstance(references, tuple) or len(references) > MAX_REFERENCES:
        raise ValueError(f"Native search supports at most {MAX_REFERENCES} selected reference cards.")
    cards = []
    skipped = []
    seen = set()
    total_lines = 0
    for card in references:
        checkpoint()
        if (not isinstance(card, ReferenceCard) or not isinstance(card.key, ReferenceKey)
                or not isinstance(card.key.source_id, str) or not card.key.source_id.strip()
                or not isinstance(card.key.entry_id, str) or not card.key.entry_id.strip()
                or card.key in seen):
            raise ValueError("Scoring requires typed reference cards with unique source and entry IDs.")
        seen.add(card.key)
        total_lines += len(card.bands)
        if total_lines > MAX_REFERENCE_BANDS:
            raise ValueError(f"Native search supports at most {MAX_REFERENCE_BANDS:,} reference lines in total.")
        if card.key in accepted:
            reason = "This reference is already accepted."
        elif not card.bands:
            reason = "No Raman reference lines were supplied."
        elif len(card.bands) > MAX_BANDS:
            reason = f"More than {MAX_BANDS} Raman reference lines were supplied."
        elif not has_evidence:
            reason = "No eligible measured bands were supplied."
        else:
            try:
                if any(not isinstance(line, ReferenceLine) for line in card.bands):
                    raise ValueError("Reference lines are not typed.")
                # Reference intensities do not share a declared scale, and are not scored.
                bands = [_spectral_band(line.band) for line in card.bands]
                views = tuple(replace(line.band, intensity=None, prominence=None) for line in card.bands)
            except ValueError:
                reason = "Invalid Raman reference line evidence."
            else:
                cards.append(_LineCard(card.key, views, bands))
                continue
        skipped.append(SkippedReference(card.key, reason))
    return cards, tuple(skipped)


def _validate_work(
    limit: int | None, cards: list[_LineCard], count: int, max_shift: float, shift_step: float, *, masks: int = 0,
    alignment_passes: int = 1,
) -> None:
    if limit is not None and (type(limit) is not int or limit < 1):
        raise ValueError("Native search result limit must be a positive integer.")
    shifts = 1 + 2 * floor((max_shift + 1.e-9) / shift_step)
    cost = sum(len(card.bands) for card in cards) * (count * alignment_passes + masks) * shifts
    if cost > _MAX_ASSIGNMENT_CELLS:
        raise ValueError("Native scoring exceeds the workflow budget; select fewer references or reduce the shift range.")


class _DetachedRamanSource:
    """One in-memory shortlist across all supplied source namespaces."""

    name = "workflow"

    def __init__(self, cards: list[_LineCard]) -> None:
        self.cards = {str(i): card for i, card in enumerate(cards)}

    def search(self, query: SourceQuery) -> list[CandidateRecord]:
        return [CandidateRecord(key, card.key.source_id, card.key.entry_id, kind=SignalKind.RAMAN)
                for key, card in self.cards.items()]

    def load_spectrum(self, candidate: CandidateRecord) -> ReferenceSpectrum:
        from vibrational_finder.models import ReferenceBandSet, ReferenceSpectrum

        return ReferenceSpectrum(
            [], [], kind=SignalKind.RAMAN, record=candidate,
            band_set=ReferenceBandSet(self.cards[candidate.key].bands, extraction_method="supplied-lines"),
        )


def native_match(request: MatchRequest) -> MatchResult:
    """Rank only the supplied lines and measured bands; do not query or accept phases."""
    checkpoint()
    _require_raman_units(request.observed.x_unit)
    if request.observed_bands is None:
        raise ValueError("Supply detected measured bands to native workflow Match.")
    evidence = request.observed_bands
    observed_bands = _evidence_bands(evidence)
    ids_by_position = {band.position: item.id for band, item in zip(observed_bands, evidence, strict=True)}
    duplicate_positions = len(ids_by_position) != len(evidence)
    parameters = normalize_native_match_parameters(request.parameters)
    max_shift = parameters["max_shift_cm1"]
    cards, skipped = _line_cards(request.references, has_evidence=bool(evidence))
    _validate_work(request.limit, cards, len(evidence), max_shift, _MATCH_STEP,
                   alignment_passes=2 if duplicate_positions else 1)
    if not cards:
        return MatchResult(_MATCH_SCALE, evidence, (), (), skipped)

    from vibrational_finder.core.data_sources import SourceQuery
    from vibrational_finder.raman_gain import compare_gain_bands
    from vibrational_finder.services.primary_raman_search import rank_raman_index

    source = _DetachedRamanSource(cards)
    # The line-only ranker uses the observation's coordinate extent, never its intensities.
    lo, hi = min(request.observed.x), max(request.observed.x)
    window = GainWindow((lo, hi))
    observed = SignalTrace([lo, hi], [0.0, 0.0], kind=SignalKind.RAMAN)
    ranking = rank_raman_index(
        (source,), SourceQuery(kind=SignalKind.RAMAN), observed, observed_bands,
        limit=request.limit or len(cards), max_shift=max_shift, refine_profiles=False,
    )
    if ranking.failures or ranking.unreadable or ranking.scanned != len(cards):
        raise ValueError("Native Match did not complete scoring the selected reference cards.")
    matches = []
    for row in ranking.matches:
        checkpoint()
        card = source.cards[row.candidate.key]
        if not duplicate_positions:
            pairs = tuple(BandAlignment(ids_by_position[position], j) for j, position in row.matched_peak_pairs or ())
        else:
            # The stock row reports positions only. Reconstruct the same assignment
            # when two evidence records share a coordinate instead of guessing an ID.
            fit = compare_gain_bands(observed_bands, card.bands, window=window, max_shift=max_shift, shift_step=_MATCH_STEP)
            pairs = tuple(BandAlignment(evidence[i].id, j) for i, j, _ in fit.pairs)
        matches.append(ScoredReference(card.key, row.score.combined, row.score.x_shift, card.views, pairs))
    checkpoint()
    return MatchResult(_MATCH_SCALE, evidence, tuple(matches), tuple(card.key for card in cards), skipped)


def _interval(value: CoordinateRange) -> tuple[float, float]:
    if not isinstance(value, CoordinateRange):
        raise ValueError("Gain requires typed coordinate ranges.")
    lower, upper = _number(value.lower), _number(value.upper)
    if lower > upper:
        raise ValueError("Gain coordinate range bounds must be ordered.")
    return lower, upper


def native_gain(request: GainRequest) -> GainResult:
    """Score residual bands in the measured, unmasked window without accepting phases."""
    checkpoint()
    incoming = request.evidence
    _require_raman_units(incoming.x_unit)
    all_bands = _evidence_bands(incoming.bands)
    if len(incoming.masked_ranges) > MAX_BANDS:
        raise ValueError(f"Native Gain supports at most {MAX_BANDS} masked intervals.")
    measured = _interval(incoming.measured_range) if incoming.measured_range is not None else None
    window = GainWindow(measured, tuple(_interval(value) for value in incoming.masked_ranges))
    active = [(item, band) for item, band in zip(incoming.bands, all_bands, strict=True)
              if window.includes(band.position)]
    evidence = tuple(item for item, _ in active)
    observed_bands = [band for _, band in active]
    parameters = normalize_native_gain_parameters(request.parameters)
    max_shift, shift_step = parameters["max_shift_cm1"], parameters["shift_step_cm1"]
    cards, skipped = _line_cards(request.references, accepted=frozenset(request.accepted), has_evidence=bool(evidence))
    _validate_work(request.limit, cards, len(evidence), max_shift, shift_step, masks=len(window.masked))
    if not cards:
        return GainResult(_GAIN_SCALE, evidence, (), (), skipped)

    from vibrational_finder.raman_gain import compare_gain_bands

    candidates = []
    for card in cards:
        checkpoint()
        fit = compare_gain_bands(
            observed_bands, card.bands, window=window, max_shift=max_shift, shift_step=shift_step,
            use_evidence_confidence=True,
        )
        if not fit.pairs:
            continue
        matched = {i for i, _, _ in fit.pairs}
        pairs = tuple(BandAlignment(evidence[i].id, j) for i, j, _ in fit.pairs)
        unexplained = tuple(item.id for i, item in enumerate(evidence) if i not in matched)
        masked = tuple(
            j for j, band in enumerate(card.bands)
            for position in (band.position + fit.shift,)
            if (measured is None or measured[0] <= position <= measured[1])
            and any(lower <= position <= upper for lower, upper in window.masked)
        )
        candidates.append(GainCandidate(
            ScoredReference(card.key, fit.quality, fit.shift, card.views, pairs), masked, unexplained,
        ))
    candidates.sort(key=lambda item: item.match.score, reverse=True)
    checkpoint()
    return GainResult(_GAIN_SCALE, evidence, tuple(candidates[:request.limit]), tuple(card.key for card in cards), skipped)
