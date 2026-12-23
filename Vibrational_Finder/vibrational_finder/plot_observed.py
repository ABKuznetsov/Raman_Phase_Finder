"""Observed spectra, overlays and measured peaks in scientific coordinates."""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np

from vibrational_finder.interface_model.plot_navigation import full_x_range
from vibrational_finder.band_plot import measured_band_items
from vibrational_finder.models import ObservedSpectrum
from vibrational_finder.plugin_api.plot_bands import BandPlotView
from vibrational_finder.plot_model import (
    AxisLabel, CanvasItemTag, CanvasLayer, ObservedPlot, PlotContent, PlotCurve,
    PlotItem, PlotPen,
)
from vibrational_finder.plot_projection import SPECTRUM_OVERLAY_COLORS, offset_intensities


def spectrum_x_limits(axes: Sequence[Sequence[float]]) -> tuple[float, float] | None:
    ranges = []
    for axis in axes:
        values = np.asarray(axis, dtype=float)
        finite = values[np.isfinite(values)]
        if finite.size:
            ranges.append((float(finite.min()), float(finite.max())))
    if not ranges:
        return None
    low = min(first for first, _last in ranges)
    high = max(last for _first, last in ranges)
    return full_x_range(low, high)


def build_observed_plot(
    spectrum: ObservedSpectrum | None, *,
    preview: bool = False,
    background_y: Sequence[float] | None = None,
    band_plot: BandPlotView | None = None,
    overlays: tuple[tuple[ObservedSpectrum, float], ...] = (),
    all_observed_black: bool = False,
) -> ObservedPlot | None:
    if spectrum is None:
        return None
    is_raman = spectrum.kind.value == "raman"
    color = "#d81b60" if is_raman else "#008ca8"
    trace_color = "#000000" if all_observed_black else color
    items: list[PlotItem] = [PlotCurve(
        spectrum.x, spectrum.y,
        CanvasItemTag(CanvasLayer.PROCESSED if preview else CanvasLayer.OBSERVED,
                      spectrum.id, f"{'preview' if preview else 'observed'}-{spectrum.id}", not preview),
        PlotPen(trace_color, 1.6), name=spectrum.name, data_item=True,
    )]
    for index, (other, offset) in enumerate(overlays):
        overlay_color = SPECTRUM_OVERLAY_COLORS[index % len(SPECTRUM_OVERLAY_COLORS)]
        trace_color = "#000000" if all_observed_black else overlay_color
        items.append(PlotCurve(
            other.x, offset_intensities(other.y, offset),
            CanvasItemTag(CanvasLayer.OBSERVED, other.id, f"observed-{other.id}"),
            PlotPen(trace_color, 1.6), name=other.name, data_item=True,
        ))
    if background_y is not None and len(background_y) == len(spectrum.x):
        items.append(PlotCurve(
            spectrum.x, background_y,
            CanvasItemTag(CanvasLayer.BACKGROUND, object_id=f"background-preview-{spectrum.id}", exportable=False),
            PlotPen("#7e8792", 1.2, "dash"), name="Background preview", data_item=True,
        ))
    if band_plot is not None:
        items.extend(measured_band_items(band_plot))
    return ObservedPlot(
        spectrum.id, spectrum.name, AxisLabel("Raman shift" if is_raman else "Wavenumber", "cm-1"),
        AxisLabel("Intensity", "a.u."),
        spectrum_x_limits((spectrum.x, *(other.x for other, _offset in overlays))),
        PlotContent(tuple(items)),
    )
