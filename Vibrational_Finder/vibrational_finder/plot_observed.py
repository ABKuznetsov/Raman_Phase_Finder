"""Observed spectra, overlays and measured peaks in scientific coordinates."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np

from vibrational_finder.interface_model.plot_navigation import full_x_range
from vibrational_finder.models import ObservedSpectrum, SpectralBand
from vibrational_finder.plot_model import (
    AxisLabel, CanvasItemTag, CanvasLayer, ObservedPlot, PlotContent, PlotCurve,
    PlotItem, PlotMarkers, PlotPen, build_band_annotations,
)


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


def _band_samples(x, y, positions, plot_node):
    """Look up measured amplitudes without resampling the plotted or exported trace."""
    if plot_node is None or not np.all(x[1:] > x[:-1]):
        # Core series need a strictly increasing axis. Preserve first-in-file ties.
        return [float(y[np.argmin(abs(x - p))]) for p in positions]
    from scientific_core.data import TimeSeries
    from scientific_core.ui_model import PlotModel

    # Only the two neighbours of each marker can be nearest. Do not box or
    # duplicate an entire high-resolution trace for a handful of annotations.
    right = np.searchsorted(x, positions)
    indices = np.unique(np.clip(np.concatenate((right - 1, right)), 0, len(x) - 1))
    data = TimeSeries(x[indices].tolist(), {"intensity": y[indices].tolist()})
    model = PlotModel.from_component(plot_node, data)
    try:
        amplitudes = model.series.values("intensity")
        return [amplitudes[model.series.nearest(float(p))] for p in positions]
    finally:
        model.close()


def _measured_band_points(spectrum, bands, offset=0.0, *, plot_node=None):
    if not bands:
        return
    x, y = np.asarray(spectrum.x, dtype=float), np.asarray(spectrum.y, dtype=float)
    finite = np.isfinite(x) & np.isfinite(y)
    if not np.any(finite):
        return
    x, y = x[finite], y[finite]
    top = float(y.max())
    span = float(np.ptp(y))
    low, high = x.min(), x.max()
    visible = [(i, b) for i, b in enumerate(bands) if low <= b.position <= high]
    if not visible:
        return
    levels = _band_samples(x, y, [b.position for _, b in visible], plot_node)
    for (i, band), level in zip(visible, levels, strict=True):
        yield i, band, level + offset, span > 0 and level > top - span * .12


def build_observed_plot(
    spectrum: ObservedSpectrum | None, *,
    preview: bool = False,
    background_y: Sequence[float] | None = None,
    bands: Sequence[SpectralBand] | None = None,
    selected_band_index: int | None = None,
    show_band_labels: bool = True,
    show_mode_labels: bool = False,
    show_assignment_labels: bool = False,
    overlays: tuple[tuple[ObservedSpectrum, float], ...] = (),
    overlay_bands: Mapping[str, Sequence[SpectralBand]] | None = None,
    all_observed_black: bool = False,
    plot_node=None,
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
    overlay_colors = ("#176e99", "#986323", "#7451a1", "#197664", "#ad4736")
    for index, (other, offset) in enumerate(overlays):
        overlay_color = overlay_colors[index % len(overlay_colors)]
        trace_color = "#000000" if all_observed_black else overlay_color
        items.append(PlotCurve(
            other.x, (np.asarray(other.y) + offset).tolist(),
            CanvasItemTag(CanvasLayer.OBSERVED, other.id, f"observed-{other.id}"),
            PlotPen(trace_color, 1.6), name=other.name, data_item=True,
        ))
        if overlay_bands and (show_mode_labels or show_assignment_labels):
            for row, band, height, below in _measured_band_points(
                other, overlay_bands.get(other.id, ()), offset, plot_node=plot_node,
            ):
                labels, _ = build_band_annotations(
                    band, band.position, height, overlay_color, other.id, f"observed-band-label-{other.id}-{row}",
                    mode=show_mode_labels, assignment=show_assignment_labels, below=below,
                )
                items.extend(labels)
    if background_y is not None and len(background_y) == len(spectrum.x):
        items.append(PlotCurve(
            spectrum.x, background_y,
            CanvasItemTag(CanvasLayer.BACKGROUND, object_id=f"background-preview-{spectrum.id}", exportable=False),
            PlotPen("#7e8792", 1.2, "dash"), name="Background preview", data_item=True,
        ))
    for index, band, marker_y, below in _measured_band_points(spectrum, bands or (), plot_node=plot_node):
        items.append(PlotMarkers(
            [band.position], [marker_y],
            CanvasItemTag(CanvasLayer.OBSERVED_BANDS, spectrum.id, f"observed-band-{spectrum.id}-{index}"),
            PlotPen("#b71c1c", 1.2), size=11 if index == selected_band_index else 8,
            brush="#ef5350", hoverable=True, use_cache=False, band_index=index,
        ))
        labels, _ = build_band_annotations(
            band, band.position, marker_y, "#b71c1c", spectrum.id, f"observed-band-label-{spectrum.id}-{index}",
            mode=show_mode_labels, assignment=show_assignment_labels,
            position=show_band_labels or index == selected_band_index, below=below, exportable=not preview,
        )
        items.extend(labels)
    return ObservedPlot(
        spectrum.id, spectrum.name, AxisLabel("Raman shift" if is_raman else "Wavenumber", "cm-1"),
        AxisLabel("Intensity", "a.u."),
        spectrum_x_limits((spectrum.x, *(other.x for other, _offset in overlays))),
        PlotContent(tuple(items)),
    )
