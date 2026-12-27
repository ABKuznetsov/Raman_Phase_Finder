"""Project accepted reference geometry into the detached frontend view."""

from collections import defaultdict
from importlib.machinery import PathFinder

from vibrational_finder.band_plot import band_label_view
from vibrational_finder.interface_model.reference_browsing import reference_preview_y
from vibrational_finder.layers.bands import matched_reference_band_positions
from vibrational_finder.plot_legends import reference_legend_entries
from vibrational_finder.plot_model import (
    CanvasLayer, PlotCurve as Curve, PlotLabel as Label, PlotMarkers, ordered_legend_samples, record_legend_samples,
)
from vibrational_finder.plugin_api.plot_legends import LegendSample
from vibrational_finder.plot_view_commands import plot_appearance_value, reference_plot_options
from vibrational_finder.plugin_api.frontend import FrontendLayer
from vibrational_finder.plugin_api.ui import ColorRGB, PlotCurve, PlotLabel, PlotLayerData, PlotMarker


_LAYERS = {
    CanvasLayer.REFERENCE_PROFILE: "reference-profile",
    CanvasLayer.REFERENCE_BANDS: "reference",
    CanvasLayer.REFERENCE_TICKS: "reference-ticks",
    CanvasLayer.ASSIGNED_BANDS: "reference-marker",
    CanvasLayer.PEAK_LABELS: "reference-positions",
    CanvasLayer.MODE_LABELS: "reference-modes",
    CanvasLayer.ASSIGNMENT_LABELS: "reference-assignments",
    CanvasLayer.UNASSIGNED_BANDS: "unassigned-bands",
}


def _rgb(value):
    try:
        return ColorRGB(*bytes.fromhex(value.removeprefix("#")))
    except (TypeError, ValueError):
        return ColorRGB(26, 115, 232)


def _project_geometry(content, units, names):
    curves, markers, labels, annotations = (defaultdict(list) for _ in range(4))
    for item in content.items:
        layer = _LAYERS[item.tag.layer]
        if isinstance(item, Curve):
            color = _rgb(item.pen.color)
            points = tuple((float(x), float(y)) for x, y in zip(item.x, item.y, strict=True))
            if item.connect == "pairs":
                curves[layer].extend(PlotCurve(points[i:i + 2], color=color) for i in range(0, len(points), 2))
            else:
                curves[layer].append(PlotCurve(points, names.get(item.tag.owner_id, ""), color))
        elif isinstance(item, PlotMarkers):
            color = _rgb(item.brush or item.pen.color)
            markers[layer].extend(PlotMarker(float(x), float(y), color=color) for x, y in zip(item.x, item.y, strict=True))
        elif isinstance(item, Label):
            labels[layer].append(PlotLabel(item.x, item.y, item.text, _rgb(item.color)))
            annotations[layer].append(band_label_view(item))
    return tuple(FrontendLayer(f"raman.reference.{layer}", PlotLayerData(
        *units, tuple(curves[layer]), tuple(markers[layer]), tuple(labels[layer])),
        annotations=tuple(annotations[layer]))
        for layer in dict.fromkeys((*curves, *markers, *labels)))


def reference_layers(spectrum, results, visible, colors, settings, *, observed_bands=(), residual_bands=()):
    return reference_projection(spectrum, results, visible, colors, settings,
                                observed_bands=observed_bands, residual_bands=residual_bands)[0]


def reference_projection(spectrum, results, visible, colors, settings, *, observed_bands=(), residual_bands=(),
                         offset=0.):
    if not results and not residual_bands:
        return (), ()
    options = reference_plot_options(settings)
    units = (spectrum.x_unit, spectrum.y_unit) if spectrum is not None else ("cm-1", "a.u.")
    residual = residual_bands if plot_appearance_value(settings, "layer_unknown_peaks_visible") else ()
    if PathFinder.find_spec("numpy") is None:
        layers, samples = _offline_layers(spectrum, results, visible, colors, units, options,
                                          observed_bands, residual, offset=offset)
    else:
        from vibrational_finder.plot_references import build_reference_plot

        content = build_reference_plot(
            results, visible, colors, observed=spectrum, relative_reference_profiles=spectrum is None,
            observed_bands=observed_bands, residual_bands=residual, display_offset=offset, **options,
        )
        names = {result.candidate.key: result.candidate.name or result.candidate.entry_id for result in results}
        layers, samples = _project_geometry(content, units, names), content.legend_samples
    return layers, reference_legend_entries(results, visible, colors, samples, standalone=spectrum is None)


def _offline_layers(spectrum, results, visible, colors, units, options, observed_bands, residual, *, offset):
    """Show stored profiles and annotated bands without numerical libraries."""
    from bisect import bisect_left
    from dataclasses import replace

    from vibrational_finder.core.scientific_options import MatchingOptions
    from vibrational_finder.plot_model import build_band_annotations

    curves, markers, labels, annotation_views = (defaultdict(list) for _ in range(4))
    samples = {}
    measured = sorted(zip(spectrum.x, spectrum.y, strict=True)) if spectrum is not None else ()
    xs, ys = zip(*measured) if measured else ((), ())
    base, span = (min(ys), max(ys) - min(ys) or 1.) if ys else (0., 1.)
    tolerance = MatchingOptions().tolerance_cm1
    for lane, result in enumerate(r for r in results if r.candidate.key in visible):
        candidate = result.candidate
        visual_key = f"{spectrum.id}-{candidate.key}" if spectrum is not None else candidate.key
        raw_color = colors.get(candidate.key, "#1a73e8")
        color = _rgb(raw_color)
        name = candidate.name or candidate.entry_id
        reference = result.aligned_reference or candidate.reference
        if options["show_profiles"] and reference is not None and reference.x and reference.y:
            values = reference_preview_y(reference.y, ys)
            points = tuple(zip(reference.x, (y + offset for y in values), strict=True))
            curves["reference-profile"].append(PlotCurve(points, name, color))
            record_legend_samples(samples, candidate.key, LegendSample("line"))

        bands = result.reference_bands or (candidate.band_set.bands if candidate.band_set is not None else ())
        strongest = max((band.intensity for band in bands), default=0.)
        saved = dict(result.matched_peak_pairs or ())
        inferred = {}
        if xs and result.matched_peak_pairs is None:
            matched = result if result.observed_bands else replace(result, observed_bands=list(observed_bands))
            inferred = matched_reference_band_positions(matched, bands, result.score.x_shift, tolerance)
        for index, band in enumerate(bands):
            position = band.position
            x = saved.get(index, inferred.get(id(band))) if xs else position + result.score.x_shift
            if options["show_reference_ticks"] and xs and xs[0] <= position <= xs[-1]:
                top = base + offset - span * (.045 + lane * .059)
                curves["reference-ticks"].append(PlotCurve(((position, top - span * .037), (position, top)), color=color))
                record_legend_samples(samples, candidate.key, LegendSample("tick"))
            if x is None or xs and not xs[0] <= x <= xs[-1]:
                continue
            y = ys[min(len(ys) - 1, bisect_left(xs, x))] if xs else (
                max(.025, band.intensity / strongest) if strongest > 0. else 1.)
            y += offset
            if options["show_bands"]:
                start = base + offset - .035 * span if xs else offset
                curves["reference"].append(PlotCurve(((x, start), (x, y)), color=color))
                record_legend_samples(samples, candidate.key, LegendSample("tick"))
            if options["show_peak_markers"]:
                markers["reference-marker"].append(PlotMarker(x, y, color=color))
                record_legend_samples(samples, candidate.key, LegendSample("marker"))
            annotations, swatches = build_band_annotations(
                band, x, y + (.055 * span if xs else 0.), raw_color, candidate.key, str(index),
                label_key=f"reference/{visual_key}/{index}", phase_name=name, position=options["show_positions"],
                mode=options["show_mode_labels"], assignment=options["show_assignment_labels"],
            )
            for item in annotations:
                layer = _LAYERS[item.tag.layer]
                labels[layer].append(PlotLabel(item.x, item.y, item.text, color))
                annotation_views[layer].append(band_label_view(item))
            record_legend_samples(samples, candidate.key, *swatches)
    markers["unassigned-bands"].extend(PlotMarker(b.position, b.intensity, color=ColorRGB(245, 124, 0)) for b in residual)
    layers = tuple(FrontendLayer(f"raman.reference.{layer}", PlotLayerData(
        *units, tuple(curves[layer]), tuple(markers[layer]), tuple(labels[layer])),
        annotations=tuple(annotation_views[layer]))
        for layer in dict.fromkeys((*curves, *markers, *labels)) if curves[layer] or markers[layer] or labels[layer])
    return layers, ordered_legend_samples(samples)
