"""Contract for substituting a peak function without replacing the optimizer."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from math import log, sqrt

import numpy as np

from vibrational_finder.core.phase_fit import GAUSSIAN_ID as GAUSSIAN_ID, GAUSSIAN_VERSION as GAUSSIAN_VERSION


FWHM_PER_SCALE = 2 * sqrt(2 * log(2))


@dataclass(frozen=True, slots=True)
class ShapeParameter:
    name: str
    initial: float
    lower: float
    upper: float


# distance = (x - center) / (FWHM / FWHM_PER_SCALE). Profiles have unit
# height. Return values are shape, derivative in distance, and derivatives
# in the extra shape parameters, in the order declared by parameters.
PeakFunction = Callable[
    [np.ndarray, tuple[np.ndarray, ...]],
    tuple[np.ndarray, np.ndarray, tuple[np.ndarray, ...]],
]


@dataclass(frozen=True, slots=True)
class PeakShape:
    function: PeakFunction
    parameters: tuple[ShapeParameter, ...] = ()
    radius: float = 5.0

    def evaluate(
        self, distance: np.ndarray, parameters: tuple[np.ndarray, ...],
    ) -> tuple[np.ndarray, np.ndarray, tuple[np.ndarray, ...]]:
        value, slope, partials = self.function(distance, parameters)
        taper = np.clip(self.radius - np.abs(distance), 0.0, 1.0)
        taper_slope = np.where((taper > 0) & (taper < 1), -np.sign(distance), 0.0)
        return value * taper, slope * taper + value * taper_slope, tuple(p * taper for p in partials)
