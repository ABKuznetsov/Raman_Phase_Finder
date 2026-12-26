"""Gain value types shared by persistence and numerical ranking."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from functools import lru_cache
from math import ceil, isfinite, sqrt
from typing import Sequence

from vibrational_finder.core.models import MatchScore, SpectralBand


@lru_cache(maxsize=32)
def shift_grid(limit: float, step: float) -> tuple[float, ...]:
    """Visit zero first, then symmetric offsets including both exact limits."""
    if not isfinite(limit) or not isfinite(step):
        raise ValueError("Shift range and step must be finite.")
    if limit <= 0:
        return (0.0,)
    step = max(0.1, step)
    count = ceil(limit / step)
    offsets = (i * step for i in range(1, count))
    return (0.0, *(s for x in offsets if x < limit for s in (-x, x)), -limit, limit)


@dataclass(frozen=True, slots=True)
class GainWindow:
    measured: tuple[float, float] | None = None
    masked: tuple[tuple[float, float], ...] = ()

    @classmethod
    def from_coordinates(cls, x: Sequence[float]) -> GainWindow:
        finite = [p for p in x if isfinite(p)]
        return cls((min(finite), max(finite)) if finite else None)

    def includes(self, p: float) -> bool:
        return (
            isfinite(p) and (self.measured is None or self.measured[0] <= p <= self.measured[1])
            and not any(lo <= p <= hi for lo, hi in self.masked)
        )


@dataclass(frozen=True, slots=True)
class GainMatch:
    quality: float
    shift: float
    pairs: tuple[tuple[int, int, float], ...]
    eligible_reference_count: int
    strong_target: int = 0
    profile_factor: float = 1.
    joint_reduction: float = 0.
    joint_shift: float = 0.

    def score(self, weights):
        return incremental_score(priority_score(self.quality, self, weights), self.joint_reduction)

    def terms(self, weights):
        terms = (("base", self.quality), ("profile", self.profile_factor), ("eligible", self.eligible_reference_count))
        if self.joint_reduction:
            terms += (("before_joint", priority_score(self.quality, self, weights)),
                      ("joint_reduction", self.joint_reduction), ("joint_shift", self.joint_shift))
        return terms

    @property
    def position_score(self):
        return self.quality / self.profile_factor if self.profile_factor > 0 else self.quality


@dataclass(frozen=True, slots=True)
class GainBandEvidence:
    new_positions: tuple[float, ...]
    masked_reference_positions: tuple[float, ...]
    unexplained_positions: tuple[float, ...]


class RamanPeakPriority(str, Enum):
    OFF = "off"
    POSITION = "position"
    INTENSITY = "intensity"


def incremental_score(prior, reduction):
    """Reward an independently supported reduction of the filtered residual."""
    return float(prior + (100. - prior) * .65 * reduction)


def align_gain_result(result, bands, gain, weights):
    """Align a shortlisted reference to residual evidence before manual acceptance."""
    matched = {i for i, _, _ in gain.pairs}
    reference = result.candidate.reference
    aligned = replace(reference, x=[value + gain.shift for value in reference.x]) if reference is not None else None
    if aligned is None and result.aligned_reference is not None:
        reference = result.aligned_reference
        delta = gain.shift - result.score.x_shift
        aligned = replace(reference, x=[value + delta for value in reference.x])
    return replace(
        result,
        score=MatchScore(
            combined=gain.score(weights),
            position=gain.position_score, coverage=100. * len(matched) / len(bands),
            matched_features=len(matched), total_features=len(bands), x_shift=gain.shift,
        ),
        observed_bands=bands,
        unassigned_bands=[band for i, band in enumerate(bands) if i not in matched],
        aligned_reference=aligned,
        matched_peak_pairs=[(j, bands[i].position) for i, j, _ in gain.pairs],
        score_terms=gain.terms(weights),
    )

def gain_band_is_strong(band: SpectralBand) -> bool:
    """Confidence is about the measured peak, not its reference intensity."""
    return band.confidence >= .75


def raman_priority_weights(
    observed: Sequence[SpectralBand], window: GainWindow, priority: RamanPeakPriority,
) -> tuple[float, ...]:
    """Weights for resolved measured bands only; reference intensities are never used."""
    if priority is RamanPeakPriority.OFF:
        return ()
    intervals = sorted(
        (band.position - radius, band.position + radius, i, band)
        for i, band in enumerate(observed)
        if isfinite(band.position)
        for radius in (max(1.7, min(6., band.width / 2)) if isfinite(band.width) else 1.7,)
    )
    weights = [0.] * len(observed)
    previous_right = float("-inf")
    for j, (lo, hi, i, band) in enumerate(intervals):
        overlaps_neighbor = previous_right >= lo or (j + 1 < len(intervals) and intervals[j + 1][0] <= hi)
        previous_right = max(previous_right, hi)
        if (overlaps_neighbor or not window.includes(band.position) or not gain_band_is_strong(band)
                or any(lo <= end and start <= hi for start, end in window.masked)):
            continue
        if priority is RamanPeakPriority.POSITION:
            weights[i] = 1.
        elif isfinite(band.prominence) and band.prominence > 0:
            weights[i] = band.prominence
    if priority is RamanPeakPriority.INTENSITY:
        maximum = max(weights, default=0.)
        if maximum:
            weights = [sqrt(weight / maximum) for weight in weights]
    return tuple(weights) if sum(weight > 0 for weight in weights) >= 2 else ()


def priority_score(score: float, match: GainMatch, weights: Sequence[float]) -> float:
    """Apply a small ranking bonus only if at least two isolated bands support it."""
    if not weights or len(match.pairs) < 2:
        return score
    strength = sorted((weights[i] / (1. + delta / 2.) for i, _, delta in match.pairs if weights[i] > 0), reverse=True)[:3]
    if len(strength) < 2:
        return score
    return min(100., score * (1. + .12 * sum(strength) / len(strength)))
