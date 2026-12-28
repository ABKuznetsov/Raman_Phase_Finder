from __future__ import annotations

from vibrational_finder.core.axis_units import require_shift

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from heapq import heappush, heapreplace
from math import ceil, isfinite

import numpy as np

from vibrational_finder.core.data_sources import SourceQuery
from vibrational_finder.core.models import CandidateRecord, MatchScore, SignalKind, SignalTrace
from vibrational_finder.core.task_runtime import map_calculations
from vibrational_finder.band_detection import BandDetectionOptions, extract_reference_band_set
from vibrational_finder.cancellation import JobCancelled, checkpoint, report_task_progress
from vibrational_finder.models import CompoundCandidate, ReferenceBandSet, ReferenceSpectrum, SpectralBand, VibrationalMatchResult
from vibrational_finder.raman_gain import (
    GainMatch, GainWindow, RamanPeakPriority, compare_raman_bands, gain_band_is_strong,
    priority_score, raman_priority_weights, prepare_bands, feasible_offsets, shift_grid,
)
from vibrational_finder.services.staged_search import ReferenceSearchSource


@dataclass(slots=True)
class RamanIndexResult:
    matches: list[VibrationalMatchResult] = field(default_factory=list)
    records: list[CandidateRecord] = field(default_factory=list)
    failures: dict[str, str] = field(default_factory=dict)
    scanned: int = 0
    unreadable: int = 0


@dataclass(slots=True)
class _Hit:
    record: CandidateRecord
    bands: ReferenceBandSet
    match: GainMatch
    reference: ReferenceSpectrum | None = None
    for_gain: bool = False
    ranked_score: float | None = None
    dominant_weights: dict[int, float] = field(default_factory=dict)

    def factors(self):
        if self.for_gain:
            return 1., 1.
        # A perfect individual line can be diagnostic, but isn't a whole fingerprint.
        support = (0.0, 0.25, 0.78, 1.0)[min(len(self.match.pairs), 3)]
        dominant = 1.
        if self.dominant_weights:
            matched = {i for i, _, _ in self.match.pairs}
            missing = sum(weight for i, weight in self.dominant_weights.items() if i not in matched)
            dominant = 1.0 - 0.35 * missing
        return support, dominant

    @property
    def score(self) -> float:
        support, dominant = self.factors()
        return self.match.quality * support * dominant


def _dominant_band_weights(bands: list[SpectralBand], window: GainWindow) -> dict[int, float]:
    """Select resolved experimental peaks using prominence above their local background."""
    intervals = []
    for i, band in enumerate(bands):
        if not window.includes(band.position):
            continue
        radius = max(1.7, band.width / 2) if isfinite(band.width) else 1.7
        intervals.append((band.position - radius, band.position + radius, i))
    if len(intervals) < 2:
        return {}
    intervals.sort()
    # Use even overlapping reliable peaks to set the scale, so a weak isolated
    # peak is not promoted when the strongest feature cannot be resolved.
    reliable = {
        i: bands[i].prominence for _, _, i in intervals
        if gain_band_is_strong(bands[i]) and isfinite(bands[i].prominence) and bands[i].prominence > 0.
    }
    threshold = 0.30 * max(reliable.values(), default=0.)
    selected = {}
    previous_right = float("-inf")
    for j, (lo, hi, i) in enumerate(intervals):
        overlaps = previous_right >= lo or (j + 1 < len(intervals) and intervals[j + 1][0] <= hi)
        previous_right = max(previous_right, hi)
        prominence = reliable.get(i)
        if not overlaps and prominence is not None and prominence >= threshold:
            selected[i] = prominence
    total = sum(selected.values())
    return {i: value / total for i, value in selected.items()}


def rank_raman_index(
    sources: Iterable[ReferenceSearchSource], query: SourceQuery, observed: SignalTrace,
    observed_bands: list[SpectralBand], *, limit: int, max_shift: float, refine_profiles: bool,
    candidate_gate: Callable[[CandidateRecord], bool] | None = None,
    for_gain: bool = False, gain_window: GainWindow | None = None, shift_step: float = 1.0,
    peak_priority: RamanPeakPriority = RamanPeakPriority.OFF, trial=None,
) -> RamanIndexResult:
    """Score all eligible local cards before capping Match or Gain results per source."""
    require_shift(observed.x_unit)
    result = RamanIndexResult()
    if not observed_bands:
        return result
    window = gain_window if for_gain and gain_window is not None else GainWindow.from_coordinates(observed.x)
    coarse_step = shift_step if for_gain else 2.0
    seen: set[str] = set()
    detection = BandDetectionOptions(backend="scipy", min_prominence=0.04, min_width_cm1=2.0)
    limit = max(1, limit)
    weights = raman_priority_weights(observed_bands, window, peak_priority)
    dominant_weights = {} if for_gain else _dominant_band_weights(observed_bands, window)
    # Keep a bounded reserve until fine alignment has resolved close scores.
    refine = not for_gain and refine_profiles and max_shift > 0
    refinement_limit = limit + min(limit, 32) if refine else limit
    pool_limit = max(refinement_limit, 2 * limit if weights else limit)

    prepared = prepare_bands(observed_bands, window, for_gain)
    offsets = shift_grid(max_shift, coarse_step) if len(prepared.query) >= 2 else (0.,)

    def compare_block(cards):
        feasible = feasible_offsets(prepared, cards, window, offsets)
        matches = []
        for card, allowed in zip(cards, feasible, strict=True):
            checkpoint()
            matches.append(compare_raman_bands(
                observed_bands, card.bands, window=window, max_shift=max_shift, shift_step=coarse_step,
                use_evidence_confidence=for_gain, prepared=prepared, offsets=allowed))
        return matches

    for source in sources:
        checkpoint()
        report_task_progress(0, None, source.name)
        hits: list[tuple[float, int, _Hit]] = []
        scanned = unreadable = 0
        first_error = ""
        try:
            # Only adapters with an authoritative native band index opt into direct
            # cache reads. User/project cards must use their current in-memory catalog.
            recipe = getattr(source, "band_recipe_version", "")
            cache = getattr(source, "reference_cache", None) if recipe else None
            records = cache.search(query, sources=[source.name], limit=-1) if cache is not None else source.search(query)
            records = [r for r in records if r.kind in (SignalKind.RAMAN, SignalKind.UNKNOWN)
                       and query.allows_formula(r.formula) and (candidate_gate is None or candidate_gate(r))]
            # Keep source access and the ranking heap on their owner thread. Bound
            # the number of unindexed profiles held while a block is being scored.
            batch_size = 400 if cache is not None else 96
            read_batch = getattr(source, "load_unindexed_profiles", None) if cache is not None else None
            archive_rows = []
            for start in range(0, len(records), batch_size):
                checkpoint()
                report_task_progress(start, len(records), source.name)
                batch = records[start:start + batch_size]
                indexed = cache.load_band_sets([row.key for row in batch], recipe) if cache is not None else {}
                # An interrupted index build may leave thousands of raw records.
                # Read each ZIP directory once per block, not once per spectrum.
                raw = None
                if read_batch is not None:
                    missing = [row for row in batch if row.key not in indexed and row.key not in seen]
                    if missing:
                        raw = read_batch(missing)
                pending = []
                for record in batch:
                    checkpoint()
                    if record.key in seen:
                        continue
                    scanned += 1
                    bands = indexed.get(record.key)
                    reference = None
                    if bands is None:
                        try:
                            reference = raw[record.key] if raw is not None else source.load_spectrum(record)
                            checkpoint()
                            require_shift(reference.x_unit, "Reference")
                            bands = reference.band_set
                            if bands is None and reference.x and reference.y:
                                bands = extract_reference_band_set(reference, detection,
                                                                  origin=record.metadata.get("origin") or "experimental")
                        except JobCancelled:
                            raise
                        except Exception as exc:
                            unreadable += 1
                            first_error = first_error or f"{type(exc).__name__}: {exc}"
                            continue
                    seen.add(record.key)
                    if bands is None or not bands.bands:
                        continue
                    pending.append((scanned, record, bands, reference))

                if not pending:
                    continue
                if trial is not None and trial.pool is not None:
                    loader = getattr(source, "load_shortlist_profiles", None)
                    try:
                        if loader and hasattr(source, "profile_archive"):
                            archive_rows.extend(pending)
                            remaining = ()
                        else:
                            remaining = pending
                        missing = [r for _, r, _, ref in remaining if ref is None]
                        loaded = loader(missing) if loader and missing else {}
                        for _, record, bands, ref in remaining:
                            trial.pool.add(source, record, bands, ref or loaded.get(record.key))
                    except JobCancelled:
                        raise
                    except Exception as exc:
                        result.failures["Elastic Net"] = str(exc)
                        trial.pool = None
                # The assignment solver allocates several float64 matrices per comparison.
                cells = len(observed_bands) * max(len(row[2].bands) for row in pending)
                # Amortize queue and machine accounting over enough matrix work.
                block_size = max(32, ceil(160_000 / cells))
                span = min(32, max(1, 131072 // (cells * len(offsets))))
                cards = [row[2] for row in pending]
                blocks = [cards[i:i+span] for i in range(0, len(cards), span)]
                groups = map_calculations(compare_block, blocks, block_size=ceil(block_size / span),
                                          memory_bytes=(4 << 20) + 64 * cells)
                matches = (match for group in groups for match in group)
                for (ordinal, record, bands, reference), match in zip(pending, matches, strict=True):
                    checkpoint()
                    if match.pairs:
                        hit = _Hit(record, bands, match, reference, for_gain=for_gain,
                                   dominant_weights=dominant_weights)
                        item = (hit.score, -ordinal, hit)
                        if len(hits) < pool_limit:
                            heappush(hits, item)
                        elif item[:2] > hits[0][:2]:
                            heapreplace(hits, item)
            if archive_rows and trial.pool is not None:
                from vibrational_finder.services.elastic_gain import archive_profiles
                try:
                    archive_profiles(trial.pool, source, archive_rows)
                except JobCancelled:
                    raise
                except Exception as exc:
                    result.failures["Elastic Net"] = str(exc)
                    trial.pool = None
        except JobCancelled:
            raise
        except Exception as exc:
            result.failures[source.name] = f"{type(exc).__name__}: {exc}"
        result.scanned += scanned
        result.unreadable += unreadable
        if unreadable and unreadable == scanned:
            result.failures.setdefault(source.name, first_error)

        # An optional extra pass reorders a wider, already scored shortlist using
        # cached matched pairs. It neither revisits the database nor loads extra profiles.
        ordered = sorted(hits, reverse=True)
        if scanned and source.name not in result.failures:
            report_task_progress(len(records), len(records), source.name)
        if ordered:
            report_task_progress(0, None, "Refining candidates…")
        if weights:
            for _, _, hit in ordered:
                hit.ranked_score = priority_score(hit.score, hit.match, weights)
            ordered.sort(key=lambda item: item[2].ranked_score, reverse=True)
        finalists = []
        shortlist = ordered[:refinement_limit]
        batch_loader = getattr(source, "load_shortlist_profiles", None)
        missing = [hit.record for _, _, hit in shortlist if hit.reference is None]
        profiles = batch_loader(missing) if batch_loader and missing else {}
        for _, _, hit in shortlist:
            checkpoint()
            if hit.reference is None:
                try:
                    hit.reference = profiles.get(hit.record.key) if batch_loader else source.load_spectrum(hit.record)
                except JobCancelled:
                    raise
                except Exception:
                    pass  # An indexed band-only match still exists without its profile.
                checkpoint()
                if hit.reference is not None:
                    try:
                        require_shift(hit.reference.x_unit, "Reference")
                    except ValueError as exc:
                        result.unreadable += 1
                        result.failures.setdefault(source.name, str(exc))
                        continue
            step = coarse_step
            if refine and _profile_supports_alignment(hit):
                refined = compare_raman_bands(observed_bands, hit.bands.bands, window=window,
                                             max_shift=max_shift, shift_step=0.5)
                if replace(hit, match=refined).score > hit.score:
                    hit.match = refined
                    step = 0.5
                    if weights:
                        hit.ranked_score = priority_score(hit.score, refined, weights)
            finalists.append((hit, step))
        finalists.sort(key=lambda pair: pair[0].ranked_score if weights else pair[0].score, reverse=True)
        for hit, step in finalists[:limit]:
            result.records.append(hit.record)
            item = _make_result(hit, observed_bands)
            support, dominant = hit.factors()
            item.score_terms = (
                ("max_shift", max_shift), ("step", step), ("eligible", hit.match.eligible_reference_count),
                ("profile", hit.match.profile_factor), ("support", support), ("dominant", dominant), ("base", hit.score),
            )
            result.matches.append(item)

    result.matches.sort(key=lambda row: row.score.combined, reverse=True)
    if trial is not None and trial.pool is not None:
        existing = {row.key for row in result.records}
        try:
            keys = trial.pool.ordered()
        except JobCancelled:
            raise
        except (ArithmeticError, RuntimeError, np.linalg.LinAlgError) as exc:
            result.failures["Elastic Net"] = str(exc)
            keys = []
        for index, key in enumerate(keys):
            if key in existing:
                continue
            checkpoint()
            source, record, bands, _ = trial.pool.rows[key]
            try:
                reference = source.load_spectrum(record)
                require_shift(reference.x_unit, "Reference")
            except JobCancelled:
                raise
            except Exception as exc:
                result.failures.setdefault(source.name, str(exc))
                continue
            row = _make_result(_Hit(record, bands, compare_block([bands])[0], reference, for_gain=True), observed_bands)
            row.score_terms = (("elastic_rank", float(index + 1)), ("base", row.score.combined))
            if index >= 5:
                trial.extra.add(key)
            result.matches.append(row)
            result.records.append(record)
    record_by_key = {row.key: row for row in result.records}
    result.records = [record_by_key[row.candidate.key] for row in result.matches]
    return result


def _profile_supports_alignment(hit: _Hit) -> bool:
    if hit.reference is None or len(hit.match.pairs) < 2:
        return False
    x = np.asarray(hit.reference.x, dtype=float)
    y = np.asarray(hit.reference.y, dtype=float)
    if x.size < 5 or y.size != x.size or not np.isfinite(x).all() or not np.isfinite(y).all():
        return False
    # Check that the trace supports the indexed lines before refining shift. Do
    # not compare relative heights, widths or shape between different samples.
    supported = 0
    for _, j, _ in hit.match.pairs:
        position = hit.bands.bands[j].position
        indices = np.flatnonzero(np.abs(x - position) <= 6.0)
        if indices.size < 3:
            continue
        local = y[indices]
        peak = int(np.argmax(local))
        if 0 < peak < len(local) - 1 and local[peak] > max(local[0], local[-1]):
            supported += 1
            if supported >= 2:
                return True
    return False


def _make_result(hit: _Hit, observed: list[SpectralBand]) -> VibrationalMatchResult:
    record, bands, match = hit.record, hit.bands.bands, hit.match
    reference = hit.reference
    if reference is not None and (not reference.x or not reference.y or len(reference.x) != len(reference.y)):
        reference = None
    paired = {i for i, _, _ in match.pairs}
    reference_candidate = CompoundCandidate(
        record.key, record.source, record.entry_id, record.name, record.formula, record.kind,
        dict(record.metadata), reference, hit.bands,
        card_payload=hit.reference.card_payload if hit.reference is not None else None,
    )
    aligned = None if reference is None else replace(
        reference, x=[value + match.shift for value in reference.x], band_set=hit.bands,
    )
    return VibrationalMatchResult(
        candidate=reference_candidate,
        score=MatchScore(combined=hit.ranked_score if hit.ranked_score is not None else hit.score, position=match.position_score,
                         coverage=100.0 * len(paired) / len(observed), matched_features=len(paired),
                         total_features=len(observed), x_shift=match.shift),
        observed_bands=observed, reference_bands=bands,
        unassigned_bands=[band for i, band in enumerate(observed) if i not in paired],
        aligned_reference=aligned,
        matched_peak_pairs=[(j, observed[i].position) for i, j, _ in match.pairs],
    )
