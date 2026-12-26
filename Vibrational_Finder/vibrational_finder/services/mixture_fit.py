"""Nonnegative joint profile evidence on a bounded Raman shortlist."""
from __future__ import annotations

import numpy as np
from scipy.ndimage import gaussian_filter1d
from scipy.optimize import nnls

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.core.gain_types import incremental_score, shift_grid


def _ordered(trace):
    x, y = np.asarray(trace.x, float), np.asarray(trace.y, float)
    if x.ndim != 1 or x.shape != y.shape or len(x) < 15 or not np.isfinite(x).all() or not np.isfinite(y).all():
        return None
    if not np.all(np.diff(x) > 0):
        order = np.argsort(x)
        x, y = x[order], y[order]
        if np.any(np.diff(x) <= 0):
            return None
    return x, y


def _profile(y, step):
    # Same linear filter for every column and the measurement. Remove slow
    # fluorescence without fitting a separate baseline for each trial shift.
    smooth = gaussian_filter1d(y, max(.5, 1. / step), mode="nearest")
    return smooth - gaussian_filter1d(smooth, min(80., 24. / step), mode="nearest")


def _column(reference, axis, shifts, target):
    points = _ordered(reference)
    if points is None:
        return None
    rx, ry = points
    if min(rx[-1], axis[-1]) - max(rx[0], axis[0]) < .5 * (axis[-1] - axis[0]):
        return None
    profile = _profile(np.interp(axis, rx, ry), axis[1] - axis[0])
    best = None
    floor = np.finfo(float).eps * np.max(np.abs(ry)) * len(ry)
    for shift in shifts:
        column = np.interp(axis - shift, axis, profile, left=0., right=0.)
        scale = np.linalg.norm(column)
        if not np.isfinite(scale) or scale <= floor:
            continue
        column /= scale
        similarity = float(column @ target)
        if best is None or similarity > best[0]:
            best = similarity, column, shift
    return best


def rank_profiles(observed, matches, accepted, max_shift, window):
    """Test exactly one extra profile against the same locked set for each row."""

    points = _ordered(observed)
    if points is None or not accepted or len(accepted) > 16:
        return
    x, y = points
    axis = np.linspace(x[0], x[-1], min(len(x), 4096))
    step = float(axis[1] - axis[0])
    if step <= 0:
        return
    target = _profile(np.interp(axis, x, y), step)
    norm = np.linalg.norm(target)
    if not np.isfinite(norm) or norm <= np.finfo(float).eps * np.max(np.abs(y)) * len(y):
        return
    target /= norm
    shifts = shift_grid(max_shift, max(1., max_shift / 12))
    fixed = []
    for reference in accepted:
        checkpoint()
        fit = _column(reference, axis, shifts, target)
        if fit is None or fit[0] <= 0:
            return
        fixed.append(fit[1])
    design = np.column_stack(fixed)
    try:
        weights, error = nnls(design, target)
    except (RuntimeError, np.linalg.LinAlgError):
        return
    if error < .05 or min(weights) <= 0:
        return
    # Estimate bounded local deviations from the global phase scales only
    # once, before testing any candidate. Keep one column per accepted ID.
    unexplained = target - design @ weights
    radius = min(80., 16. / step)
    power = gaussian_filter1d(design**2, radius, axis=0)
    offset = gaussian_filter1d(design * unexplained[:, None], radius, axis=0)
    denominator = (power + .05 * power.max(axis=0)) * weights
    relative = np.divide(offset, denominator, out=np.zeros_like(offset),
                         where=denominator > np.finfo(float).eps)
    adjusted = design * (1. + np.clip(relative, -.25, .25))
    try:
        updated, new_error = nnls(adjusted, target)
    except (RuntimeError, np.linalg.LinAlgError):
        return
    if new_error < error and min(updated) > 0:
        design, weights, error = adjusted, updated, new_error
        if error < .05:
            return
    residual = (target - design @ weights) / error
    names = {ref.name.strip().casefold() for ref in accepted if ref.name.strip()}
    # Require the profile to support the new lines themselves. A better fit
    # to the tail of an accepted peak alone is not evidence of another phase.
    for row in sorted(matches, key=lambda item: item.score.combined, reverse=True)[:80]:
        checkpoint()
        candidate = row.candidate
        name = candidate.name.strip().casefold() or candidate.key
        if name in names or candidate.reference is None:
            continue
        fit = _column(candidate.reference, axis, shifts, residual)
        if fit is None or fit[0] < .1:
            continue
        support = np.zeros(len(axis), bool)
        for j, _ in row.matched_peak_pairs or ():
            band = row.reference_bands[j]
            center = band.position + fit[2]
            if window is not None and not window.includes(center):
                continue
            support |= np.abs(axis - center) <= max(3., min(40., band.width))
        independent = float(fit[1][support] @ residual[support])
        if independent < .15 or independent < .5 * fit[0]:
            continue
        # Always start from the accepted design. A proposal from one row
        # must never become part of the next row without user acceptance.
        try:
            coefficients, remaining = nnls(np.column_stack((design, fit[1])), target)
        except (RuntimeError, np.linalg.LinAlgError):
            continue
        if min(coefficients) <= 0:
            continue
        reduction = max(0., 1. - (remaining / error) ** 2)
        prior = row.score.combined
        row.score.combined = incremental_score(prior, reduction)
        row.score_terms += (("before_joint", prior), ("joint", float(coefficients[-1])),
                            ("joint_shift", fit[2]), ("joint_reduction", float(reduction)))
