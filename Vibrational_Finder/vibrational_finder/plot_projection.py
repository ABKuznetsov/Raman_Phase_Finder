"""Choose and normalize the displayed spectrum stack without a GUI."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import replace
from math import isfinite

from vibrational_finder.models import ObservedSpectrum
from vibrational_finder.plot_display_commands import plot_display_settings
from vibrational_finder.project_model import observed_spectra
from vibrational_finder.project_state import VibrationalProjectState


SPECTRUM_OVERLAY_COLORS = ("#176e99", "#986323", "#7451a1", "#197664", "#ad4736")


def project_spectra_for_display(
    state: VibrationalProjectState, active: ObservedSpectrum | None, *,
    ordered: Iterable[ObservedSpectrum] | None = None,
    reveal_active: bool = False,
) -> tuple[ObservedSpectrum | None, tuple[tuple[ObservedSpectrum, float], ...]]:
    """Return the primary spectrum and display-only overlays for this project view."""
    settings = plot_display_settings(state.ui)
    if active is None and state.working_references:
        return None, ()
    if not settings.stacked or (reveal_active and active is not None and active.id not in state.visible_observed_keys):
        return display_spectrum(active, normalized=settings.normalized), ()
    return stack_spectra(
        observed_spectra(state) if ordered is None else ordered, active, state.visible_observed_keys,
        normalized=settings.normalized, offset_percent=settings.offset_percent,
    )


def offset_intensities(values: Sequence[float], offset: float) -> Sequence[float]:
    """Apply the projected vertical shift when drawing or exporting a trace."""
    return [value + offset for value in values] if offset else values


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
    primary = next((item for item in chosen if active is not None and item.id == active.id), chosen[0])
    # Axes, units and magnitudes must agree before spectra can share a canvas.
    axes = (primary.kind, primary.x_unit, primary.y_unit)
    chosen = [item for item in chosen if (item.kind, item.x_unit, item.y_unit) == axes]
    primary_index = next(index for index, item in enumerate(chosen) if item.id == primary.id)
    chosen = [display_spectrum(item, normalized=normalized) for item in chosen]
    primary = chosen[primary_index]
    if not offset_percent:
        return primary, tuple((item, 0.) for item in chosen if item.id != primary.id)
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
