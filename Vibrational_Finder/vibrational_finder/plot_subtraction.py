"""Backend-independent geometry and annotations for phase subtraction plots."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np

from vibrational_finder.core.phase_fit import FittedBand, PhaseSubtractionFit
from vibrational_finder.models import ObservedSpectrum, SpectralBand
from vibrational_finder.plot_model import (
    CanvasItemTag, CanvasLayer, LegendSample, PlotContent, PlotCurve, PlotItem, PlotMarkers, PlotPen,
    build_band_annotations, ordered_legend_samples, record_legend_samples,
)


def build_subtraction_plot(
    spectrum: ObservedSpectrum, phases: Mapping[str, tuple[str, str]], bands: Sequence[FittedBand],
    settings: Mapping, *, offset: float, normalization: tuple[float, float], exportable: bool,
    background: tuple[Sequence[float], Sequence[float]] | None = None,
    experiment: tuple[Sequence[float], Sequence[float]] | None = None,
    residual_visible: bool = True,
    hidden_phases: frozenset[str] = frozenset(),
) -> PlotContent:
    """Describe optional fit components and the measured positions without changing the trace."""
    x, y = np.asarray(spectrum.x), np.asarray(spectrum.y)
    finite = np.isfinite(x) & np.isfinite(y)
    if not np.any(finite):
        return PlotContent()
    x, y = x[finite], y[finite]
    order = np.argsort(x)
    x, y = x[order], y[order]
    bottom = float(np.min(y)) + offset
    span = float(np.ptp(y)) or 1.0
    origin, scale = normalization
    items: list[PlotItem] = []
    if background is not None:
        background_x, background_y = background
        background_at_samples = np.interp(x, background_x, background_y)
        if settings.get("subtraction_background_visible", True) and settings.get("layer_background_visible", True):
            items.append(PlotCurve(
                x, (background_at_samples - origin) * scale + offset,
                CanvasItemTag(CanvasLayer.PROCESSED, spectrum.id, f"subtraction-background-{spectrum.id}", exportable),
                PlotPen("#778392", 1.3, "dot"),
            ))
    phase_settings = settings.get("subtraction_phase_layers", {})
    marker_groups = {}
    phase_rows = {}
    profiles = {}
    labels = []
    label_guides = {}
    samples_by_phase = {}
    for i, band in enumerate(bands):
        if not x[0] <= band.position <= x[-1]:
            continue
        key = band.phase_key or ""
        options = phase_settings.get(key, {})
        if key in hidden_phases or not options.get("visible", True):
            continue
        _name, color = phases.get(key, ("", "#515661"))
        profile_visible = bool(key and options.get("profile", False))
        gaussian_visible = bool(options.get("gaussians", False))
        component_x, component_y = np.asarray(band.curve_x), np.asarray(band.curve_y)
        if profile_visible:
            values = profiles.setdefault(key, np.zeros(x.size))
            values += np.interp(x, component_x, component_y, left=0, right=0)
            record_legend_samples(samples_by_phase, key, LegendSample("line"))
        if gaussian_visible:
            in_range = (component_x >= x[0]) & (component_x <= x[-1])
            baseline = np.interp(component_x, background_x, background_y) if background is not None else band.baseline
            gaussian_height = (component_y + baseline - origin) * scale + offset
            items.append(PlotCurve(
                component_x[in_range], gaussian_height[in_range],
                CanvasItemTag(CanvasLayer.REFERENCE_PROFILE, spectrum.id, f"subtraction-gaussian-{i}", exportable),
                PlotPen(color, 1.25, "dash"),
            ))
            record_legend_samples(samples_by_phase, key, LegendSample("dash"))
        if band.removed:
            row = phase_rows.setdefault(key, len(phase_rows))
            height = bottom - (.035 + .035 * row) * span
            markers_on = settings.get("subtraction_removed_markers", True)
        else:
            height = float(np.interp(band.position, x, y)) + offset
            markers_on = settings.get("subtraction_remaining_markers", True)
        markers_visible = markers_on and options.get("markers", True)
        if markers_visible:
            marker_groups.setdefault((key, band.removed), (color, [], []))
            _, positions, heights = marker_groups[key, band.removed]
            positions.append(band.position)
            heights.append(height)
            record_legend_samples(samples_by_phase, key, LegendSample("tick" if band.removed else "marker"))
        mode = bool(options.get("modes", False))
        assignment = bool(options.get("assignments", False))
        position = bool(options.get("positions", False) or (mode or assignment) and not (
            mode and band.mode or assignment and band.assignment
        ))
        if not (mode or assignment or position):
            continue
        # A lower reference tick is not a peak. Anchor labels independently
        # to the local modeled lobe or to the corresponding visible trace.
        if (profile_visible or gaussian_visible) and component_x.size:
            valid = np.flatnonzero((component_x >= x[0]) & (component_x <= x[-1]))
            peak = valid[np.argmax(np.abs(component_y[valid]))] if valid.size else None
        else:
            peak = None
        if profile_visible and peak is not None:
            labels.append((key, component_x[peak], None, i, band, color, mode, assignment, position))
        elif experiment is not None:
            level = (float(np.interp(band.position, *experiment)) - origin) * scale + offset
            labels.append((key, band.position, level, i, band, color, mode, assignment, position))
        elif gaussian_visible and peak is not None:
            labels.append((key, component_x[peak], gaussian_height[peak], i, band, color, mode, assignment, position))
        elif not key and not band.removed and residual_visible:
            labels.append((key, band.position, height, i, band, color, mode, assignment, position))
        else:
            residual_y = float(np.interp(band.position, x, y)) + offset
            start, tip = residual_y + .025 * span, residual_y + .08 * span
            positions, heights = label_guides.setdefault(color, ([], []))
            positions.extend((band.position, band.position))
            heights.extend((start, tip))
            record_legend_samples(samples_by_phase, key, LegendSample("tick"))
            labels.append((key, band.position, tip, i, band, color, mode, assignment, position))
    for key, values in profiles.items():
        _name, color = phases[key]
        baseline = float(np.max(y)) + offset if np.min(values) < 0 else bottom
        if background is not None:
            baseline = (background_at_samples - origin) * scale + offset
        profiles[key] = baseline + values * scale
        items.append(PlotCurve(
            x, profiles[key],
            CanvasItemTag(CanvasLayer.REFERENCE_PROFILE, spectrum.id, f"subtraction-profile-{key}", exportable),
            PlotPen(color, 1.6),
        ))
    for key, label_x, level, i, band, color, mode, assignment, position in labels:
        if level is None:
            level = float(np.interp(label_x, x, profiles[key]))
        annotations, samples = build_band_annotations(
            SpectralBand(position=band.position, intensity=max(map(abs, band.curve_y), default=0.),
                         mode=band.mode, assignment=band.assignment),
            label_x, level, color, spectrum.id, f"subtraction-label-{i}",
            mode=mode, assignment=assignment, position=position, exportable=exportable,
            phase_name=phases.get(key, ("", ""))[0],
        )
        items.extend(annotations)
        record_legend_samples(samples_by_phase, key, *samples)
    for i, (color, (positions, heights)) in enumerate(label_guides.items()):
        items.append(PlotCurve(
            positions, heights,
            CanvasItemTag(CanvasLayer.REFERENCE_TICKS, spectrum.id, f"subtraction-anchor-tick-{i}", exportable),
            PlotPen(color, 1.35), connect="pairs",
        ))
    for i, ((_key, removed), (color, positions, heights)) in enumerate(marker_groups.items()):
        layer = CanvasLayer.REFERENCE_TICKS if removed else CanvasLayer.ASSIGNED_BANDS
        items.append(PlotMarkers(
            positions, heights, CanvasItemTag(layer, spectrum.id, f"subtraction-marker-{i}", exportable),
            PlotPen(color, 1.6), symbol="tick" if removed else "o", size=9 if removed else 7,
            brush=None if removed else color,
        ))
    return PlotContent(tuple(items), ordered_legend_samples(samples_by_phase))


def build_subtraction_experiment(
    spectrum: ObservedSpectrum, fit: PhaseSubtractionFit, normalization: tuple[float, float],
) -> PlotCurve:
    origin, scale = normalization
    return PlotCurve(
        np.asarray(fit.x), (np.asarray(fit.measured) - origin) * scale,
        CanvasItemTag(CanvasLayer.OBSERVED, spectrum.id, f"subtraction-experiment-{spectrum.id}"),
        PlotPen("#47434b", 1.35), data_item=True, z=-1,
    )
