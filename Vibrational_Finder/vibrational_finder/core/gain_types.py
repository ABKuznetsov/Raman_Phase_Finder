"""Gain value types shared by persistence and numerical ranking."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from math import isfinite
from typing import Sequence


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


@dataclass(frozen=True, slots=True)
class GainBandEvidence:
    new_positions: tuple[float, ...]
    masked_reference_positions: tuple[float, ...]
    unexplained_positions: tuple[float, ...]


class RamanPeakPriority(str, Enum):
    OFF = "off"
    POSITION = "position"
    INTENSITY = "intensity"
