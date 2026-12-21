"""Choose and normalize the displayed spectrum stack without a GUI."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

from math import isfinite

from vibrational_finder.models import ObservedSpectrum


def display_spectrum(spectrum: ObservedSpectrum | None, *, normalized: bool) -> ObservedSpectrum | None:
    if spectrum is None or not normalized:
        return spectrum
    try:
        import numpy as np
    except ImportError:
        finite = [v for v in spectrum.y if isfinite(v)]
        if not finite:
            return spectrum
        low = min(finite)
        span = max(finite) - low or 1.
        return replace(spectrum, y=[(v - low) / span if isfinite(v) else v for v in spectrum.y])
    y = np.array(spectrum.y, dtype=float)
    finite = np.isfinite(y)
    if np.any(finite):
        values = y[finite]
        y[finite] = (values - values.min()) / (float(np.ptp(values)) or 1.)
    return replace(spectrum, y=y.tolist())


def stack_spectra(
    spectra: Iterable[ObservedSpectrum], active: ObservedSpectrum | None, checked_ids: Iterable[str], *,
    normalized: bool, offset_percent: int,
) -> tuple[ObservedSpectrum | None, tuple[tuple[ObservedSpectrum, float], ...]]:
    checked = set(checked_ids)
    chosen = [item for item in spectra if item.id in checked]
    if not chosen:
        return None, ()
    primary = active if active is not None and active.id in checked else chosen[0]
    # Axes, units and magnitudes must agree before spectra can share a canvas.
    axes = (primary.kind, primary.x_unit, primary.y_unit)
    chosen = [item for item in chosen if (item.kind, item.x_unit, item.y_unit) == axes]
    primary_index = next(index for index, item in enumerate(chosen) if item.id == primary.id)
    chosen = [display_spectrum(item, normalized=normalized) for item in chosen]
    primary = chosen[primary_index]
    if len(chosen) == 1:
        return primary, ()
    try:
        import numpy as np
    except ImportError:
        finite_traces = ([v for v in item.y if isfinite(v)] for item in chosen)
        span = max((max(values) - min(values) for values in finite_traces if values), default=0.0)
    else:
        traces = (np.asarray(item.y, dtype=float) for item in chosen)
        finite_traces = (values[np.isfinite(values)] for values in traces)
        span = max((float(np.ptp(values)) for values in finite_traces if values.size), default=0.0)
    step = (span or 1.0) * offset_percent / 100.0
    return primary, tuple((item, (index - primary_index) * step) for index, item in enumerate(chosen)
                          if item.id != primary.id)
