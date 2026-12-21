"""Project detached Match DTOs onto the bounded scorer protocol and back."""

from __future__ import annotations

from math import isfinite
from numbers import Real

from vibrational_finder.plugin_api.analysis import (
    EvidenceBand, MatchRequest, MatchResult, ScoredReference, ScoreScale, SkippedReference,
)
from vibrational_finder.plugin_api.background import SpectrumView
from vibrational_finder.plugin_api.common import BandView
from vibrational_finder.plugin_api.data import ReferenceCard, ReferenceKey, ReferenceLine


MAX_MATCH_CARDS = 32
MAX_MATCH_REFERENCE_BANDS = 256
MAX_MATCH_OBSERVED_BANDS = 1_000
_SKIP_REASON = "Skipped by the external Match scorer."
_EVALUATION_FIELDS = {"source_id", "entry_id", "score"}


def _number(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError(f"{label} must be a finite number.")
    try:
        numeric = float(value)
    except OverflowError as exc:
        raise ValueError(f"{label} must be a finite number.") from exc
    if not isfinite(numeric):
        raise ValueError(f"{label} must be a finite number.")
    return numeric


def _nonempty_text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be nonempty text.")
    return value


def _band_payload(band: BandView) -> dict:
    if not isinstance(band, BandView):
        raise ValueError("Match requires detached bands.")
    width = _number(band.width, "Band width") if band.width is not None else None
    if width is not None and width < 0:
        raise ValueError("A band width cannot be negative.")
    return {
        "position": _number(band.position, "Band position"),
        "intensity": _number(band.intensity, "Band intensity") if band.intensity is not None else None,
        "width": width,
    }


def _card_payload(card: ReferenceCard) -> dict:
    if not isinstance(card, ReferenceCard) or not isinstance(card.key, ReferenceKey):
        raise ValueError("Match requires reference cards with source and entry IDs.")
    for text in (card.name, card.formula):
        if text is not None and not isinstance(text, str):
            raise ValueError("Match reference names and formulae must be text or unknown.")
    if len(card.bands) > MAX_MATCH_REFERENCE_BANDS:
        raise ValueError(f"A Match reference card can supply at most {MAX_MATCH_REFERENCE_BANDS} bands.")
    if any(not isinstance(line, ReferenceLine) for line in card.bands):
        raise ValueError("Match reference cards must supply detached reference lines.")
    return {
        "source_id": _nonempty_text(card.key.source_id, "Reference source ID"),
        "entry_id": _nonempty_text(card.key.entry_id, "Reference entry ID"),
        "name": card.name,
        "formula": card.formula,
        "bands": [_band_payload(line.band) for line in card.bands],
    }


def encode_match_request(request: MatchRequest) -> dict:
    if not isinstance(request, MatchRequest) or not isinstance(request.observed, SpectrumView):
        raise ValueError("The Match worker requires a detached MatchRequest and observed spectrum.")
    if request.limit is not None and (type(request.limit) is not int or request.limit < 1):
        raise ValueError("The Match result limit must be a positive integer.")
    if not isinstance(request.references, tuple) or len(request.references) > MAX_MATCH_CARDS:
        raise ValueError(f"A Match worker batch can contain at most {MAX_MATCH_CARDS} reference cards.")
    references = [_card_payload(card) for card in request.references]
    if len({card.key for card in request.references}) != len(references):
        raise ValueError("Match reference keys must be unique within the batch.")
    observed_bands = None
    if request.observed_bands is not None:
        if not isinstance(request.observed_bands, tuple) or len(request.observed_bands) > MAX_MATCH_OBSERVED_BANDS:
            raise ValueError(f"A Match worker batch can contain at most {MAX_MATCH_OBSERVED_BANDS} observed bands.")
        observed_bands = []
        seen = set()
        for item in request.observed_bands:
            if not isinstance(item, EvidenceBand):
                raise ValueError("Match requires detached observed band evidence.")
            ident = _nonempty_text(item.id, "Evidence band ID")
            if ident in seen:
                raise ValueError("Match evidence band IDs must be unique.")
            seen.add(ident)
            observed_bands.append({"id": ident, **_band_payload(item.band)})
    parameters = dict(request.parameters)
    if any(
        not isinstance(key, str) or not key or type(value) not in (str, bool, int, float)
        or (type(value) is float and not isfinite(value))
        for key, value in parameters.items()
    ):
        raise ValueError("Match worker parameters must be named finite scalars.")
    observed = request.observed
    return {
        "observed": {"x": observed.x, "y": observed.y, "x_unit": observed.x_unit, "y_unit": observed.y_unit},
        "observed_bands": observed_bands,
        "references": references,
        "parameters": parameters,
    }


def decode_match_result(request: MatchRequest, response: dict) -> MatchResult:
    if response.keys() != {"score_scale", "evaluations"}:
        raise ValueError("Match scorer must return the score scale and evaluations.")
    scale = response["score_scale"]
    if not isinstance(scale, dict) or scale.keys() != {"metric", "unit"}:
        raise ValueError("Match score scale must declare a metric and unit.")
    score_scale = ScoreScale(_nonempty_text(scale["metric"], "Match metric"),
                             _nonempty_text(scale["unit"], "Match score unit"))
    evaluations = response["evaluations"]
    if not isinstance(evaluations, list) or len(evaluations) != len(request.references):
        raise ValueError("Match scorer must return exactly one evaluation per supplied reference.")
    reference_keys = {card.key for card in request.references}
    by_reference = {}
    for evaluation in evaluations:
        if not isinstance(evaluation, dict) or evaluation.keys() not in (_EVALUATION_FIELDS, _EVALUATION_FIELDS | {"reason"}):
            raise ValueError("A Match evaluation must declare a source ID, entry ID and score, with optional reason.")
        key = ReferenceKey(_nonempty_text(evaluation["source_id"], "Match evaluation source ID"),
                           _nonempty_text(evaluation["entry_id"], "Match evaluation entry ID"))
        if key not in reference_keys or key in by_reference:
            raise ValueError("Match scorer returned an unknown or duplicate reference key.")
        raw_score = evaluation["score"]
        score = _number(raw_score, "Match score") if raw_score is not None else None
        reason = evaluation.get("reason", "")
        if not isinstance(reason, str):
            raise ValueError("A Match skip reason must be text.")
        by_reference[key] = (score, reason.strip() or _SKIP_REASON)

    matches, skipped = [], []
    for card in request.references:
        score, reason = by_reference[card.key]
        if score is None:
            skipped.append(SkippedReference(card.key, reason))
        else:
            matches.append(ScoredReference(card.key, score, reference_bands=tuple(line.band for line in card.bands)))
    evaluated = tuple(match.reference for match in matches)
    matches.sort(key=lambda match: -match.score)
    return MatchResult(score_scale, request.observed_bands or (), tuple(matches[:request.limit]), evaluated, tuple(skipped))
