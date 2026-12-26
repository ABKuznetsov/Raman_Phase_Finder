"""Configuration values for standard methods, without their implementations."""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType

from vibrational_finder.metadata import METHOD_VERSION
from vibrational_finder.plugin_api.background import MethodRef, ParameterSpec

from .gain_types import GainWindow


ARPLS_LOG10_LAMBDA = ParameterSpec("log10_lambda", "Smoothness log10(lambda)", "integer", 6, 2, 10, 1)
ARPLS_METHOD = MethodRef("raman", "raman.baseline.arpls", "1.0.0", None)
NATIVE_BAND_DETECTOR = MethodRef("raman", "raman.band_detection.default", METHOD_VERSION, None)
NATIVE_SMOOTHERS = ("savgol", "moving", "gaussian")
NATIVE_SMOOTHING_DEFAULTS = MappingProxyType({"window": 9, "polyorder": 2, "gaussian_sigma": 1.0, "passes": 1})


def auto_smoothing_window(x, y) -> int:
    """Choose the same odd window in lightweight frontends and numerical services."""
    # The point-count bound fixes the result for short traces.
    if len(y) < 650:
        return 5
    try:
        import numpy as np
    except ImportError:
        from itertools import pairwise
        from math import isfinite
        from statistics import median

        diffs = [s for a, b in pairwise(x) if (s := abs(float(b) - float(a))) > 0 and isfinite(s)]
        step = median(diffs) if diffs else None
    else:
        diffs = np.abs(np.diff(np.asarray(x, dtype=float)))
        diffs = diffs[np.isfinite(diffs) & (diffs > 0)]
        step = float(np.median(diffs)) if len(diffs) else None
    by_step = int(round(7.0 / max(step, 1.e-6))) if step else len(y) // 500 * 2 + 5
    window = max(5, min(21, by_step, len(y) // 650 * 2 + 5))
    return window if window % 2 else window + 1


def native_smoothing_method(method: str) -> MethodRef:
    if method not in NATIVE_SMOOTHERS:
        raise ValueError("Unsupported built-in smoothing method.")
    return MethodRef("raman", f"raman.smoothing.{method}", METHOD_VERSION, None)


@dataclass(slots=True)
class BandDetectionOptions:
    min_prominence: float = 0.05
    min_distance_cm1: float = 8.0
    min_width_cm1: float = 0.0
    max_bands: int = 80
    direction: str = "auto"
    backend: str = "auto"
    fit_peaks: bool = False
    fit_profile: str = "PseudoVoigt"


@dataclass(slots=True)
class PreprocessingOptions:
    baseline_order: int = 0
    baseline_method: str = "none"
    smoothing_window: int = 0
    smoothing_method: str = "moving"
    gaussian_sigma: float = 1.0
    despike: bool = False
    normalize: str = "max"


@dataclass(slots=True)
class MatchingOptions:
    tolerance_cm1: float = 12.0
    max_shift_cm1: float = 8.0
    shift_step_cm1: float = 1.0
    preprocessing: PreprocessingOptions | None = None
    band_detection: BandDetectionOptions | None = None
    symmetric_reference_evidence: bool = False
    position_only: bool = False
    gain_window: GainWindow | None = None
