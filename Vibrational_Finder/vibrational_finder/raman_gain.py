from __future__ import annotations

from dataclasses import replace
from math import isfinite, sqrt
from statistics import quantiles
from typing import NamedTuple, Sequence

import numpy as np
from scipy.optimize import linear_sum_assignment

# Keep the gain value types available from their original module.
from vibrational_finder.core.gain_types import (
    GainBandEvidence, GainMatch, GainWindow, RamanPeakPriority, align_gain_result, gain_band_is_strong,
    priority_score, raman_priority_weights, shift_grid,
)
from vibrational_finder.models import SpectralBand


_WEAK_WEIGHT = .25

def describe_gain_bands(
    observed: Sequence[SpectralBand], reference: Sequence[SpectralBand], match: GainMatch,
    *, window: GainWindow,
) -> GainBandEvidence:
    """Keep shared/ambiguous windows distinct from new measured evidence."""
    paired = {i for i, _, _ in match.pairs}
    aligned = (band.position + match.shift for band in reference)
    masked = {p for p in aligned if isfinite(p)
              and (window.measured is None or window.measured[0] <= p <= window.measured[1])
              and any(lo <= p <= hi for lo, hi in window.masked)}
    return GainBandEvidence(
        tuple(sorted(observed[i].position for i in paired)),
        tuple(sorted(masked)),
        tuple(sorted(band.position for i, band in enumerate(observed) if i not in paired)),
    )


def _height(band: SpectralBand) -> float:
    # Prefer local prominence over absolute height on a sloping background.
    value = band.prominence if band.prominence > 0 else band.intensity
    return value if isfinite(value) and value > 0 else 0.


def _width_agreement(observed, reference):
    """Bound the influence of FWHM differences between instruments."""
    a, b = observed.width, reference.width
    if not (isfinite(a) and isfinite(b) and a > 0 and b > 0):
        return 1.
    ratio = min(a, b) / max(a, b)
    return .5 + ratio / (1. + ratio * ratio)


def compare_raman_bands(observed, reference, *, window, **options) -> GainMatch:
    """Rescore the positional alignment using scale-independent band evidence."""
    if options.get("prepared") is None:
        options["prepared"] = prepare_bands(observed, window, options.get("use_evidence_confidence", False))
    fit = compare_gain_bands(observed, reference, window=window, **options)
    if not fit.pairs:
        return fit
    measured = options["prepared"].heights
    expected = {j: _height(b) for j, b in enumerate(reference) if window.includes(b.position + fit.shift)}
    # Missing heights or placeholder sticks carry no relative intensity evidence.
    if not all(measured.values()) or not all(expected.values()) or len(set(expected.values())) < 2:
        agreement = sum(_width_agreement(observed[i], reference[j]) for i, j, _ in fit.pairs) / len(fit.pairs)
        return replace(fit, quality=fit.quality * agreement, profile_factor=agreement)
    total_obs, total_ref = sum(measured.values()), sum(expected.values())
    # Fit the relative pattern on the assigned subset. Unrelated peaks may
    # belong to other phases, but missing reference peaks still count.
    assigned = sum(measured[i] for i, _, _ in fit.pairs)
    overlap = sum(sqrt((measured[i] / assigned) * (expected[j] / total_ref))
                  * _width_agreement(observed[i], reference[j]) for i, j, _ in fit.pairs)
    # Keep some preference for explaining prominent experimental peaks.
    agreement = min(1., overlap) ** 2 * (assigned / total_obs) ** .25
    factor = .15 + .85 * agreement
    if not options.get("use_evidence_confidence") and len(fit.pairs) >= 2:
        # Prefer consistent relative heights for a dominant phase, without
        # requiring every weak admixture to reproduce the same peak ratios.
        pairs = [(measured[i] / assigned, expected[j] / total_ref) for i, j, _ in fit.pairs]
        norm = sqrt(sum(a*a for a, _ in pairs) * sum(b*b for _, b in pairs))
        if norm:
            factor *= .4 + .6 * min(1., sum(a*b for a, b in pairs) / norm)
    # Tversky reverse search: missing reference lines matter more than
    # additional sample lines. Keep the positional penalty on sparse hits.
    count = len(fit.pairs)
    if count >= 2:
        reverse = count / (len(expected) + .1 * (len(measured) - count))
        symmetric = 2. * count / (len(expected) + len(measured))
        factor *= .5 + .5 * reverse / symmetric
    return replace(fit, quality=fit.quality * factor, profile_factor=factor)


class PreparedBands(NamedTuple):
    query: list
    sigma: np.ndarray
    weak: np.ndarray | None
    weighted: bool
    strong_target: int
    weights: np.ndarray | None
    tolerances: np.ndarray | None
    observed_mass: float
    positions: np.ndarray
    central_range: tuple
    heights: dict


def prepare_bands(observed, window, use_evidence_confidence):
    """Prepare once per search, never retain a mutable observation across commands."""
    weights = tolerances = None
    query = [(i, band) for i, band in enumerate(observed) if window.includes(band.position)]
    # Width is only a proxy for positional uncertainty, never an unlimited tolerance.
    widths = np.array([band.width if isfinite(band.width) and band.width > 0 else 0.0 for _, band in query])
    sigma = np.clip(.32 * widths, 1.7, 3.2)
    weak = np.array([not gain_band_is_strong(band) for _, band in query]) if use_evidence_confidence else None
    weighted = weak is not None and bool(weak.any())
    strong_target = min(3, len(query) - int(np.count_nonzero(weak))) if weak is not None else 0
    if weighted:
        weights = np.where(weak, _WEAK_WEIGHT, 1.)
        tolerances = np.where(weak, np.minimum(2.45 * sigma, 3.0), 2.45 * sigma)
        observed_mass = float(weights.sum())
    else:
        observed_mass = len(query)
    positions = np.array([band.position for _, band in query])
    central_range = ()
    if use_evidence_confidence and len(query) >= 4:
        # Use the middle 80% so a stray band at either edge doesn't define the range.
        span_limits = quantiles(positions.tolist(), n=10, method="inclusive")
        if span_limits[-1] > span_limits[0]:
            central_range = (span_limits[0], span_limits[-1])
    return PreparedBands(query, sigma, weak, weighted, strong_target, weights, tolerances,
                         observed_mass, positions, central_range, {i: _height(b) for i, b in query})


def feasible_offsets(prepared, cards, window, offsets):
    """Bound possible pair counts over a block. Only discard provably impossible shifts."""
    lengths = [len(card.bands) for card in cards]
    cells = sum(lengths) * len(prepared.query) * len(offsets)
    if not cells or min(lengths) == 0 or cells > 131072:
        return [None] * len(cards)
    refs = np.fromiter((b.position for card in cards for b in card.bands), dtype=float)
    if not np.isfinite(refs).all():
        return [None] * len(cards)
    shifts = np.asarray(offsets)
    aligned = refs[None, :] + shifts[:, None]
    valid = np.ones(aligned.shape, dtype=bool)
    if window.measured is not None:
        low, high = window.measured
        valid &= (aligned >= low) & (aligned <= high)
    for low, high in window.masked:
        valid &= (aligned < low) | (aligned > high)
    distance = np.abs((prepared.positions[:, None] - refs)[None, :, :] - shifts[:, None, None])
    possible = distance / prepared.sigma[None, :, None] <= 2.45
    if prepared.weighted:
        possible &= distance <= prepared.tolerances[None, :, None]
    possible &= valid[:, None, :]
    # Two distinct reference columns and two distinct query rows are necessary
    # for any nonzero offset. The exact assignment still decides all ties.
    starts = np.cumsum([0, *lengths[:-1]])
    columns = np.add.reduceat(possible.any(axis=1), starts, axis=1)
    rows = np.logical_or.reduceat(possible, starts, axis=2).sum(axis=1)
    keep = np.minimum(rows, columns) >= np.where(shifts[:, None] == 0., 1, 2)
    return [tuple(offsets[j] for j in np.flatnonzero(mask)) for mask in keep.T]


def compare_gain_bands(
    observed: Sequence[SpectralBand], reference: Sequence[SpectralBand], *,
    window: GainWindow = GainWindow(), max_shift: float = 8.0, shift_step: float = 1.0,
    use_evidence_confidence: bool = False, prepared=None, offsets=None,
) -> GainMatch:
    """Soft two-sided positional coverage with a bounded tolerance per observed band."""
    # A Raman Gain mask lives in measured coordinates. A reference band can
    # enter or leave it as the whole reference is translated.
    refs = [(i, band.position) for i, band in enumerate(reference) if isfinite(band.position)]
    prepared = prepared or prepare_bands(observed, window, use_evidence_confidence)
    query, sigma, weak, weighted, strong_target, weights, tolerances, observed_mass, positions, central_range, _ = prepared
    nominal_ref_count = sum(window.includes(p) for _, p in refs)
    best = GainMatch(0.0, 0.0, (), nominal_ref_count)
    if not refs or not query:
        return best

    if strong_target:
        best = GainMatch(0.0, 0.0, (), nominal_ref_count, strong_target)
    if offsets == ():
        return best
    ref_positions = np.array([p for _, p in refs])
    differences = positions[:, None] - ref_positions[None, :]
    shifts = offsets if offsets is not None else (
        shift_grid(max_shift, shift_step) if min(len(query), len(refs)) >= 2 else (0.0,))
    # Reject offsets that cannot yield the required number of pairs before
    # constructing assignment matrices. Bound the scratch array for long lists.
    if offsets is None and len(shifts) > 1 and differences.size * len(shifts) <= 32768:
        distance = np.abs(differences[None, :, :] - np.asarray(shifts)[:, None, None])
        counts = np.count_nonzero(distance / sigma[None, :, None] <= 2.45, axis=(1, 2))
        shifts = tuple(s for s, n in zip(shifts, counts) if n >= (2 if s else 1))
        if not shifts:
            return best
    eligible_by_shift = None
    crosses_edge = window.measured is not None and (
        ref_positions.min() - max_shift < window.measured[0]
        or ref_positions.max() + max_shift > window.measured[1]
    )
    if crosses_edge or window.masked:
        aligned = ref_positions[None, :] + np.asarray(shifts)[:, None]
        eligible_by_shift = np.ones(aligned.shape, dtype=bool)
        if window.measured is not None:
            low, high = window.measured
            eligible_by_shift &= (aligned >= low) & (aligned <= high)
        for low, high in window.masked:
            eligible_by_shift &= (aligned < low) | (aligned > high)
    all_columns = np.arange(len(refs))
    for shift_index, shift in enumerate(shifts):
        eligible_columns = all_columns if eligible_by_shift is None else np.flatnonzero(eligible_by_shift[shift_index])
        eligible_count = len(eligible_columns)
        if eligible_count < (2 if shift else 1):
            continue
        eligible_differences = differences if eligible_count == len(refs) else differences[:, eligible_columns]
        delta = np.abs(eligible_differences - shift)
        scaled = delta / sigma[:, None]
        strength = np.where(scaled <= 2.45, np.exp(-.5 * scaled ** 2), 0.)
        if weighted:
            strength = np.where(delta <= tolerances[:, None], strength * weights[:, None], 0.)
        rows, columns = linear_sum_assignment(-strength)
        positive = strength[rows, columns] > 0
        rows, columns = rows[positive], columns[positive]
        weak_only = False
        strong_pairs = len(rows)
        if weighted:
            weak_pairs = weak[rows]
            if np.count_nonzero(weak_pairs) < 2:
                rows, columns = rows[~weak_pairs], columns[~weak_pairs]
                weak_pairs = weak[rows]
            strong_pairs = len(rows) - int(np.count_nonzero(weak_pairs))
            weak_only = bool(len(rows) and not strong_pairs)
            if shift and weak_only and len(rows) < 3:
                continue  # Don't learn an offset from two marginal peaks alone.
        if shift and len(rows) < 2:
            continue
        shift_penalty = np.exp(-.5 * (shift / max(max_shift, .1)) ** 2)
        quality = float(200 * strength[rows, columns].sum() / (observed_mass + eligible_count) * shift_penalty)
        if weak_only:
            # Even exact weak-only coverage (40/100 before this factor) is tentative.
            quality *= .625
        if strong_target:
            if strong_pairs == 1:
                # Sparse references can have perfect coverage from a single peak;
                # weak supporting bands cannot turn it into a strong identification.
                quality *= .25
            elif strong_pairs == 2 and strong_target == 3:
                quality *= .90  # Prefer a third strong match, without discarding two-band candidates.
        if central_range and len(rows):
            low, high = central_range
            matched_positions = positions[rows]
            covered_span = max(0., min(high, float(matched_positions.max())) - max(low, float(matched_positions.min())))
            # Keep a local or single-band match visible, but prefer support across
            # the residual fingerprint when there is more of it to explain.
            quality *= .5 + .5 * (covered_span / (high - low))
        if quality > best.quality:
            best = GainMatch(
                quality, shift,
                tuple((query[i][0], refs[eligible_columns[j]][0], float(delta[i, j])) for i, j in zip(rows, columns)),
                eligible_count,
                strong_target,
            )
    return best
