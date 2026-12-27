"""Shared geometry, label placement and hit testing for plotted spectral bands."""

from bisect import bisect_left
from dataclasses import dataclass, replace
from math import isfinite

from vibrational_finder.band_controller import band_target
from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.plugin_api.frontend import ADD_PLOT_BAND, DELETE_PLOT_BAND
from vibrational_finder.plugin_api.plot_bands import BandLabelView, BandMarkerView, BandPlotView
from vibrational_finder.plot_model import (
    CanvasItemTag, CanvasLayer, PlotLabel, PlotMarkers, PlotPen, build_band_annotations,
)


BAND_LINE = "#b71c1c"
BAND_FILL = "#ef5350"
BAND_PREVIEW_LINE = "#176e99"
BAND_PREVIEW_FILL = "#49a9d3"
_LABEL_LAYERS = {"position": CanvasLayer.PEAK_LABELS, "mode": CanvasLayer.MODE_LABELS,
                 "assignment": CanvasLayer.ASSIGNMENT_LABELS}
_LABEL_KINDS = {layer: kind for kind, layer in _LABEL_LAYERS.items()}
_PRIORITY = {kind: index for index, kind in enumerate(_LABEL_LAYERS)}


@dataclass(frozen=True, slots=True)
class PlotBandDrag:
    """Horizontal marker drag with the original pointer-to-marker offset."""

    marker: BandMarkerView
    pointer_x: float
    x_range: tuple[float, float]

    def position(self, x: float) -> float:
        low, high = self.x_range
        return min(high, max(low, self.marker.x + (x - self.pointer_x)))


def band_plot_menu(plot: BandPlotView, target: ArtifactRef | None, x: float):
    """One shared context action for a marker or for open space on the spectrum."""
    if plot.preview:
        return None
    if target is not None:
        return DELETE_PLOT_BAND, target, {}
    if plot.add_target is not None:
        return ADD_PLOT_BAND, plot.add_target, {"position": x}
    return None


def band_label_view(label: PlotLabel) -> BandLabelView:
    return BandLabelView(label.x, label.y, label.text, label.color, _LABEL_KINDS[label.tag.layer],
                         label.anchor_y, label.selected, label.key, label.strength, label.details, label.mode, label.symmetry, label.assignment)


def label_priority(kind: str) -> int:
    return _PRIORITY[kind]


def measured_band_size(size: float, selected: bool) -> float:
    return size + 3 if selected else size


def measured_band_hit(hits, x: float, y: float):
    """Choose the closest visible band marker in screen pixels."""
    nearest = None
    for marker, sx, sy, size in hits:
        distance = (x - sx) ** 2 + (y - sy) ** 2
        if distance <= max(5., size / 2.) ** 2 and (nearest is None or distance < nearest[0]):
            nearest = distance, marker
    return nearest[1] if nearest is not None else None


def place_band_label(point, size, anchor, bounds, occupied, *, rows=4):
    """Keep the peak anchor fixed and try successive rows away from its trace."""
    x, y = point
    left, top, right, bottom = bounds
    if not (left <= x <= right and top <= y <= bottom):
        return None
    width, height = size
    for row in range(rows):
        level = anchor + row * (1 if anchor > 0 else -1)
        x1, y1 = x - width / 2, y - level * height
        x2, y2 = x1 + width, y1 + height
        if left <= x1 and x2 <= right and top <= y1 and y2 <= bottom and not any(
                x1 < b and x2 > a and y1 < d and y2 > c for a, c, b, d in occupied):
            occupied.append((x1 - 2, y1 - 1, x2 + 2, y2 + 1))
            return (x1, y1, x2, y2), level
    return None


def place_mode_label(point, size, bounds, occupied):
    """Keep long assignments inside the plot but never show off-screen modes."""
    x, y = point
    left, top, right, bottom = bounds
    if not (left <= x <= right and top <= y <= bottom):
        return None
    half = size[0] / 2
    center = min(max(x, left + half + 2), right - half - 2)
    return place_band_label((center, y), size, 1, bounds, occupied)


def _sample_numpy(x, y, bands, plot_node, np):
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    finite = np.isfinite(x) & np.isfinite(y)
    if not np.any(finite):
        return
    x, y = x[finite], y[finite]
    low, high = x.min(), x.max()
    visible = [(i, band) for i, band in enumerate(bands) if low <= band.position <= high]
    if not visible:
        return
    positions = [band.position for _, band in visible]
    if np.all(x[1:] > x[:-1]):
        right = np.clip(np.searchsorted(x, positions), 0, len(x) - 1)
        left = np.maximum(0, right - 1)
        if plot_node is not None:
            from scientific_core.data import TimeSeries
            from scientific_core.ui_model import PlotModel

            indices = np.unique(np.concatenate((left, right)))
            data = TimeSeries(x[indices].tolist(), {"intensity": y[indices].tolist()})
            model = PlotModel.from_component(plot_node, data)
            try:
                amplitudes = model.series.values("intensity")
                levels = [amplitudes[model.series.nearest(float(p))] for p in positions]
            finally:
                model.close()
        else:
            levels = y[np.where(np.asarray(positions) - x[left] <= x[right] - positions, left, right)]
    else:
        levels = (y[np.argmin(abs(x - p))] for p in positions)
    top, span = float(y.max()), float(np.ptp(y))
    for (index, band), level in zip(visible, levels, strict=True):
        yield index, band, float(level), span > 0 and level > top - span * .12


def _sample_python(x, y, bands):
    points = tuple((a, b) for a, b in zip(x, y, strict=True) if isfinite(a) and isfinite(b))
    if not points:
        return
    x, y = zip(*points)
    low, high = min(x), max(x)
    top, span = max(y), max(y) - min(y)
    increasing = all(a < b for a, b in zip(x, x[1:]))
    for index, band in enumerate(bands):
        if low <= band.position <= high:
            if increasing:
                row = bisect_left(x, band.position)
                nearest = min(range(max(0, row - 1), min(len(x), row + 1)), key=lambda i: abs(x[i] - band.position))
            else:
                nearest = min(range(len(x)), key=lambda i: abs(x[i] - band.position))
            level = y[nearest]
            yield index, band, level, span > 0 and level > top - span * .12


def _band_samples(x, y, bands, plot_node):
    if not bands:
        return ()
    try:
        import numpy as np
    except ImportError:
        return _sample_python(x, y, bands)
    return _sample_numpy(x, y, bands, plot_node, np)


def project_measured_bands(traces, sample_bands, *, selected=None, positions=False, modes=False, assignments=False,
                           plot_node=None, editable_spectrum_id=None, preview=False) -> BandPlotView:
    """Sample each measured band on its own displayed curve, including its vertical offset."""
    markers, labels = [], []
    add_target = None
    for owner, x, y, offset in traces:
        if not preview and owner == editable_spectrum_id and len(x):
            add_target = ArtifactRef("spectrum", owner)
        for index, band, level, below in _band_samples(x, y, sample_bands.get(owner, ()), plot_node):
            target = band_target(owner, index)
            if preview:
                target = ArtifactRef("band-preview", target.id)
            highlighted = target == selected
            position, height = float(band.position), float(level + offset)
            markers.append(BandMarkerView(target, owner, position, height, highlighted))
            text, _ = build_band_annotations(
                band, position, height, BAND_PREVIEW_LINE if preview else BAND_LINE, owner,
                f"observed-band-{target.id}",
                mode=modes, assignment=assignments, position=positions or highlighted, below=below,
            )
            labels.extend(replace(band_label_view(label), selected=highlighted) for label in text)
    return BandPlotView(tuple(markers), tuple(labels), add_target, preview)


def measured_band_options(settings, *, inspect=False):
    from vibrational_finder.plot_view_commands import plot_appearance_value

    return {
        "positions": inspect or plot_appearance_value(settings, "layer_peak_labels_visible"),
        "modes": plot_appearance_value(settings, "layer_reference_mode_labels_visible"),
        "assignments": plot_appearance_value(settings, "layer_reference_assignment_labels_visible"),
    }


def measured_band_items(projected: BandPlotView):
    """Translate the measured-band contract to the common canvas primitives."""
    markers = tuple(
        PlotMarkers((marker.x,), (marker.y,),
                    CanvasItemTag(CanvasLayer.OBSERVED_BANDS, marker.spectrum_id, f"observed-band-{marker.target.id}",
                                  exportable=not projected.preview),
                    PlotPen(BAND_PREVIEW_LINE if projected.preview else BAND_LINE, 1.2),
                    size=measured_band_size(8, marker.selected), brush=BAND_PREVIEW_FILL if projected.preview else BAND_FILL,
                    hoverable=not projected.preview, use_cache=False, selected=marker.selected,
                    band_target=None if projected.preview else marker.target)
        for marker in projected.markers
    )
    labels = tuple(
        PlotLabel(label.x, label.y, label.text, label.color, label.anchor_y,
                  CanvasItemTag(_LABEL_LAYERS[label.kind], object_id=f"observed-band-label-{index}",
                                exportable=not projected.preview), label.selected, label.key,
                  label.strength, label.details, label.mode, label.symmetry, label.assignment)
        for index, label in enumerate(projected.labels)
    )
    return (*markers, *labels)


def label_patch(settings, key, offset):
    offsets = dict(settings.label_offsets)
    if offset is None:
        offsets.pop(key, None)
    else:
        offsets[key] = list(offset)
    return {"label_offsets": offsets}


def layout_labels(entries, settings, bounds, occupied, measure):
    """Combine fields at one anchor. Store drag offsets in units of text height."""
    left, top, right, bottom = bounds
    groups = {}
    for token, label, x, y in entries:
        if left <= x <= right and top <= y <= bottom:
            groups.setdefault((x, y, label.anchor_y > 0), []).append((token, label))

    def priority(group):
        labels = [label for _, label in group[1]]
        return (not any(l.key in settings.label_offsets for l in labels),
                not any(l.selected for l in labels), -max(l.strength for l in labels), group[0])

    for (x, y, above), members in sorted(groups.items(), key=priority):
        by_band = {}
        for token, label in sorted(members, key=lambda p: label_priority(p[1].kind)):
            by_band.setdefault(label.key or label.color, []).append((token, label))
        key = min(by_band, key=lambda k: (k not in settings.label_offsets,
                                         not any(l.selected for _, l in by_band[k]),
                                         -by_band[k][0][1].strength))
        offset = settings.label_offsets.get(key)
        if settings.label_density == "pinned" and offset is None:
            continue
        fields = {}
        for token, label in by_band[key]:
            text = label.text
            if label.kind == "mode" and not settings.label_symmetry and label.symmetry:
                text = label.mode
            if text:
                fields.setdefault(text, token)
        if not fields:
            continue
        token = next(iter(fields.values()))
        details = "\n".join(dict.fromkeys(l.details or l.text for _, l in members))
        suffix = f" +{len(by_band)-1}" if len(by_band) > 1 else ""
        full = " · ".join(fields) + suffix
        options = [full]
        auto = settings.label_density == "auto" and offset is None
        if auto and len(fields) > 1:
            options.append(next(iter(fields)) + suffix)
        for text in options:
            w, h = measure(token, text)
            if offset is not None:
                cx, cy = x + offset[0]*h, y + offset[1]*h
                a = min(max(cx-w/2, left), right-w)
                b = min(max(cy-h/2, top), bottom-h)
                rect = a, b, a+w, b+h
                occupied.append(rect)
            else:
                anchor = 1.2 if above else -.2
                placed = place_band_label((x, y), (w, h), anchor, bounds, occupied,
                                          rows=2 if auto else 4)
                if placed:
                    rect = placed[0]
                elif not auto:
                    a = min(max(x-w/2, left), right-w)
                    b = min(max(y-anchor*h, top), bottom-h)
                    rect = a, b, a+w, b+h
                else:
                    continue
            yield token, key, text, details, rect, (x, y)
            break
