"""Backend-independent geometry and legend content for reference plot layers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace

import numpy as np

from vibrational_finder.core.scientific_options import MatchingOptions
from vibrational_finder.layers.bands import matched_reference_band_positions
from vibrational_finder.models import ObservedSpectrum, SpectralBand, VibrationalMatchResult
from vibrational_finder.plot_model import (
    CanvasItemTag, CanvasLayer, LegendSample, PlotContent, PlotCurve, PlotLabel, PlotMarkers, PlotPen,
    build_band_annotations, ordered_legend_samples, record_legend_samples,
)


def build_reference_plot(
    results: Sequence[VibrationalMatchResult],
    visible_keys: set[str],
    colors: Mapping[str, str],
    *,
    residual_bands: list[SpectralBand] | None = None,
    observed: ObservedSpectrum | None = None,
    preview_key: str | None = None,
    preserve_view: bool = True,
    show_profiles: bool = True,
    show_preview_profile: bool = False,
    show_bands: bool = True,
    show_peak_markers: bool = False,
    show_reference_ticks: bool = False,
    show_positions: bool = False,
    show_mode_labels: bool = False,
    show_assignment_labels: bool = False,
    display_offset: float = 0.0,
    fit_markers: bool = False,
    observed_bands: Sequence[SpectralBand] = (),
    relative_reference_profiles: bool = False,
    residual_owner: str = "residual",
) -> PlotContent:
    items: list[PlotCurve | PlotMarkers | PlotLabel] = []
    measured = _finite_sorted_trace(observed)
    samples_by_phase = {}
    lane_index = 0
    for result in results:
        key = result.candidate.key
        if key not in visible_keys:
            continue
        color = colors.get(key, "#1a73e8")
        is_preview = key == preview_key
        visual_key = f"{observed.id}-{key}" if observed is not None else key
        reference = result.aligned_reference or result.candidate.reference
        bands = result.reference_bands or (
            list(result.candidate.band_set.bands) if result.candidate.band_set is not None else []
        )
        profile_visible = show_preview_profile if is_preview else show_profiles
        # A profile-only card has no line preview to fall back to without a sample.
        if is_preview and observed is None and not bands and show_profiles:
            profile_visible = True
        if profile_visible and reference is not None and reference.x and reference.y:
            y = np.asarray(_reference_display_y(reference.y, observed, profile=True), dtype=float)
            if relative_reference_profiles and observed is None:
                finite_y = y[np.isfinite(y)]
                if finite_y.size:
                    y = (y - finite_y.min()) / (float(np.ptp(finite_y)) or 1.0)
            y = y + display_offset
            items.append(PlotCurve(
                reference.x, y,
                CanvasItemTag(CanvasLayer.REFERENCE_PROFILE, key, f"reference-profile-{visual_key}", not is_preview),
                PlotPen(color, 1.4, "dash" if is_preview else "solid"),
                ignore_bounds=preserve_view,
            ))
            record_legend_samples(samples_by_phase, key, LegendSample("dash" if is_preview else "line"))
        if bands and (show_bands or show_peak_markers or show_reference_ticks
                      or show_positions or show_mode_labels or show_assignment_labels):
            reference_positions = np.asarray([band.position for band in bands], dtype=float)
            nominal_preview = measured is None or (
                is_preview and result.matched_peak_pairs is None and not result.observed_bands and not observed_bands
            )
            positions = reference_positions + result.score.x_shift if nominal_preview else _matched_peak_x(
                result, bands, observed_bands,
            )
            valid = np.isfinite(positions)
            if measured is not None:
                grid, trace = measured
                valid &= (positions >= grid[0]) & (positions <= grid[-1])
                span = float(np.ptp(trace)) or float(np.max(np.abs(trace))) or 1.0
                spectrum_base = float(trace.min()) + display_offset
                first_lane_top = spectrum_base - span * .045
                drawn_x = positions[valid]
                peak_y = np.interp(drawn_x, grid, trace)
                heights = peak_y + display_offset
                if show_bands:
                    # Start just above the nearest comparison row, even when
                    # that row is hidden. Browse previews have no comparison row.
                    start = spectrum_base if is_preview else first_lane_top + span * .010
                    bases = np.full_like(heights, start)
                if show_positions or show_mode_labels or show_assignment_labels:
                    label_y = _nearby_trace_tops(grid, trace, drawn_x) + display_offset + span * .055
                if show_reference_ticks and not is_preview:
                    top = first_lane_top - span * lane_index * .059
                    height = span * .037
                    bottom, middle = top - height, top - height / 2
                    lane_x, lane_y = [], []
                    for index, nominal in enumerate(reference_positions):
                        if np.isfinite(nominal) and (grid[0] <= nominal <= grid[-1] or valid[index]):
                            lane_x.extend((nominal, nominal))
                            lane_y.extend((bottom, middle))
                            if valid[index]:
                                lane_x.extend((positions[index], positions[index]))
                                lane_y.extend((middle, top))
                    if lane_x:
                        items.append(_reference_lines(
                            np.asarray(lane_x), np.asarray(lane_y), color, key,
                            f"reference-ticks-{visual_key}", layer=CanvasLayer.REFERENCE_TICKS,
                            ignore_bounds=not fit_markers,
                        ))
                        record_legend_samples(samples_by_phase, key, LegendSample("tick"))
                        lane_index += 1
            else:
                intensities = np.asarray([band.intensity for band in bands], dtype=float)
                valid &= np.isfinite(intensities)
                strengths = np.clip(intensities[valid], 0.0, None)
                maximum = float(np.max(strengths, initial=0))
                heights = np.maximum(strengths / maximum, .025) if maximum > 0 else np.ones_like(strengths)
                heights += display_offset
                bases = np.full_like(heights, display_offset)
                label_y = heights if show_bands else bases
            if not np.any(valid):
                continue
            positions = positions[valid]
            if show_bands:
                items.append(_reference_lines(
                    np.repeat(positions, 2), np.column_stack((bases, heights)).ravel(), color, key,
                    f"reference-bands-{visual_key}", exportable=not is_preview, ignore_bounds=not fit_markers,
                ))
                record_legend_samples(samples_by_phase, key, LegendSample("tick"))
            if show_peak_markers and (not nominal_preview or (measured is None and not is_preview)):
                items.append(PlotMarkers(
                    positions, heights,
                    CanvasItemTag(CanvasLayer.ASSIGNED_BANDS, key, f"reference-markers-{visual_key}", not is_preview),
                    PlotPen("#ffffff", 1),
                    symbol="o", size=8, brush=color, use_cache=False,
                    ignore_bounds=measured is not None or preserve_view, z=3,
                ))
                record_legend_samples(samples_by_phase, key, LegendSample("marker"))
            if (show_positions or show_mode_labels or show_assignment_labels) and (not nominal_preview or measured is None):
                for index, x, y in zip(np.flatnonzero(valid), positions, label_y, strict=True):
                    labels, annotations = build_band_annotations(
                        bands[index], x, y, color, key, f"reference-band-label-{visual_key}-{index}",
                        position=show_positions, label_key=f"reference/{visual_key}/{index}",
                        phase_name=result.candidate.name or result.candidate.entry_id,
                        mode=show_mode_labels, assignment=show_assignment_labels,
                        exportable=not is_preview,
                    )
                    items.extend(labels)
                    record_legend_samples(samples_by_phase, key, *annotations)
    residual = list(residual_bands or [])
    if residual:
        items.append(PlotMarkers(
            [float(band.position) for band in residual],
            [float(band.intensity) for band in residual],
            CanvasItemTag(CanvasLayer.UNASSIGNED_BANDS, residual_owner, f"residual-bands-{residual_owner}"),
            PlotPen("#f57c00", 1.5),
            symbol="x", size=10, use_cache=False, ignore_bounds=True,
        ))
    return PlotContent(tuple(items), ordered_legend_samples(samples_by_phase))


def _reference_lines(x, y, color, owner, object_id, *, layer=CanvasLayer.REFERENCE_BANDS,
                     exportable=True, ignore_bounds=False) -> PlotCurve:
    return PlotCurve(
        x, y, CanvasItemTag(layer, owner, object_id, exportable), PlotPen(color, 1.3),
        connect="pairs", ignore_bounds=ignore_bounds,
    )


def _matched_peak_x(result, bands, sample_bands) -> np.ndarray:
    positions = np.full(len(bands), np.nan)
    if result.matched_peak_pairs is not None:
        for index, observed_x in result.matched_peak_pairs:
            if 0 <= index < len(bands):
                positions[index] = observed_x
        return positions
    # Older projects did not save pairs; use their detected bands and the legacy
    # one-to-one association, never a nominal position as a measured peak.
    if not result.observed_bands and sample_bands:
        result = replace(result, observed_bands=list(sample_bands))
    matched = matched_reference_band_positions(result, bands, result.score.x_shift, MatchingOptions().tolerance_cm1)
    return np.asarray([matched.get(id(band), np.nan) for band in bands], dtype=float)


def _finite_sorted_trace(observed):
    if observed is None:
        return None
    x, y = np.asarray(observed.x, dtype=float), np.asarray(observed.y, dtype=float)
    finite = np.isfinite(x) & np.isfinite(y)
    if not np.any(finite):
        return None
    x, y = x[finite], y[finite]
    order = np.argsort(x, kind="stable")
    return x[order], y[order]


def _nearby_trace_tops(x, y, positions):
    # A nearby maximum gives the mark clearance from a slightly displaced
    # peak without moving the reference wavenumber or asserting a match.
    tops = np.interp(positions, x, y)
    for index, (left, right) in enumerate(zip(np.searchsorted(x, positions - 4.0),
                                             np.searchsorted(x, positions + 4.0, side="right"), strict=True)):
        if right > left:
            tops[index] = max(tops[index], y[left:right].max())
    return tops


def _reference_display_y(values: list[float], observed: ObservedSpectrum | None, *, profile: bool = False):
    if observed is None or not observed.y:
        return values
    y = np.asarray(values, dtype=float)
    measured = np.asarray(observed.y, dtype=float)
    measured = measured[np.isfinite(measured)]
    finite = y[np.isfinite(y)]
    if not len(measured) or not len(finite):
        return values
    bottom = np.min(measured)
    span = float(np.ptp(measured)) or 1.0
    if profile:
        relative = (y - np.min(finite)) / (float(np.ptp(finite)) or 1.0)
    else:
        relative = np.clip(y / max(1.0, float(np.max(finite))), 0.0, 1.0)
    return bottom + span * relative
