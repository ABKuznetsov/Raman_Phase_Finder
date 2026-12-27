"""Common legend contents, positioning and project edits."""

from bisect import bisect_left, bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from math import isfinite

from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.plugin_api.plot_legends import LegendSample, PhaseLegendEntry, PlotLegend
from vibrational_finder.plot_model import ordered_legend_samples, record_legend_samples
from vibrational_finder.plot_view_commands import apply_plot_view_command, multi_legend_mode


REFERENCE_COLOR = "#1a73e8"
_POSITION_FIELDS = {
    "references": "reference_legend_position",
    "common": "multi_common_legend_position",
    "modes": "mode_legend_position",
    "single": "single_legend_positions",
    "stack": "multi_legend_positions",
}


@dataclass(frozen=True, slots=True)
class LegendSpectrum:
    id: str
    name: str
    color: str
    visible: bool = True


def legend_position(value: object) -> tuple[float, float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    try:
        x, y = map(float, value)
    except (TypeError, ValueError, OverflowError):
        return None
    return (x, y) if isfinite(x) and isfinite(y) else None


def _position_for(settings, scope, spectrum_id=None):
    value = settings.get(_POSITION_FIELDS[scope])
    if spectrum_id is not None:
        value = value.get(spectrum_id) if isinstance(value, Mapping) else None
    return legend_position(value)


def reference_legend_entries(results, visible, colors, samples, *, standalone=False):
    return tuple(
        PhaseLegendEntry(card.key, card.name or card.entry_id, colors.get(card.key, REFERENCE_COLOR),
                         samples.get(card.key, ()))
        for result in results if (card := result.candidate).key in visible
        and (not standalone or card.key in samples)
    )


def subtraction_legend_entries(phases, samples, *, background, experiment=False, residual=False,
                               residual_color="#d81b60"):
    entries = []
    if background:
        entries.append(PhaseLegendEntry("subtraction-background", "Background", "#778392", (LegendSample("dot"),)))
    if experiment:
        entries.append(PhaseLegendEntry("subtraction-experiment", "Experiment", "#47434b", (LegendSample("line"),)))
    if residual:
        entries.append(PhaseLegendEntry("subtraction-residual", "Residual", residual_color, (LegendSample("dash"),)))
    entries.extend(PhaseLegendEntry(key, name, color, samples[key])
                   for key, (name, color) in phases.items() if key in samples)
    if "" in samples:
        entries.append(PhaseLegendEntry("subtraction-unassigned", "Unassigned bands", "#515661", samples[""]))
    return tuple(entries)


def build_plot_legends(spectra, phases_by_spectrum, settings, *, multi=False, independent_entries=()):
    names_visible = bool(settings.get("legend_visible", True))
    phases_visible = settings.get("phase_names_visible", True)
    examples = settings.get("legend_examples", False)

    def compact(entry):
        if examples:
            return entry
        sample = next((s for s in entry.samples if not s.text), LegendSample("marker"))
        return replace(entry, samples=(sample,))

    if not phases_visible and not names_visible:
        return ()
    mode = multi_legend_mode(settings) if multi else "individual"
    scope = "stack" if multi else "single"
    common = {entry.key: entry for entry in independent_entries} if phases_visible else {}
    samples = {}
    boxes = []
    for spectrum in spectra:
        entries = phases_by_spectrum.get(spectrum.id, ()) if phases_visible else ()
        if not spectrum.visible and not entries:
            continue
        if mode == "common":
            for entry in entries:
                common.setdefault(entry.key, entry)
                record_legend_samples(samples, entry.key, *entry.samples)
        local = tuple(compact(e) for e in entries) if mode == "individual" else ()
        symbols = ()
        if mode == "common":
            symbols = tuple(dict.fromkeys((common[e.key].color, e.key) for e in entries))
        if names_visible or local:
            boxes.append(PlotLegend(ArtifactRef("plot-legend", f"{scope}:{spectrum.id}"), local,
                                    _position_for(settings, scope, spectrum.id), spectrum.id,
                                    spectrum.name if names_visible else "", spectrum.color, symbols))
    if common:
        scope = "references" if independent_entries else "common"
        merged = ordered_legend_samples(samples)
        entries = tuple(compact(replace(entry, samples=merged.get(key, entry.samples))) for key, entry in common.items())
        boxes.insert(0, PlotLegend(ArtifactRef("plot-legend", scope), entries, _position_for(settings, scope)))
    return tuple(boxes)


def with_mode_key(legends, labels, settings):
    """Only pair fields belonging to the very same band."""
    if not settings.get("mode_legend_visible"):
        return legends
    entries = {}
    for label in labels:
        mode = " · ".join(dict.fromkeys(t for t in (label.mode, label.symmetry) if t))
        if mode and label.assignment:
            key = f"{mode} — {label.assignment}"
            entries.setdefault(key, PhaseLegendEntry(key, key, "#434343"))
    if not entries:
        return legends
    key = PlotLegend(ArtifactRef("plot-legend", "modes"), tuple(entries.values()), _position_for(settings, "modes"))
    return (*legends, key)


def move_plot_legend(document, target: ArtifactRef, x: float, y: float) -> bool:
    if target.kind != "plot-legend" or not all(type(value) in (float, int) for value in (x, y)):
        return False
    position = legend_position((x, y))
    scope, _, owner = target.id.partition(":")
    key = _POSITION_FIELDS.get(scope)
    if position is None or key is None:
        return False
    if scope in {"single", "stack"}:
        stored = document.state.ui.plot_view_settings.get(key)
        if not any(item.id == owner for item in document.state.raman_spectra):
            return False
        positions = {key: list(saved) for key, value in stored.items()
                     if (saved := legend_position(value)) is not None} if isinstance(stored, Mapping) else {}
        positions[owner] = list(position)
        return apply_plot_view_command(document, {key: positions})
    return not owner and apply_plot_view_command(document, {key: list(position)})


@dataclass(frozen=True, slots=True)
class LegendViewport:
    box: tuple[float, float, float, float]
    view: tuple[tuple[float, float], tuple[float, float]]

    def data(self, x, y):
        left, top, right, bottom = self.box
        (xlo, xhi), (ylo, yhi) = self.view
        return (xlo + (x - left) * (xhi - xlo) / (right - left),
                ylo + (bottom - y) * (yhi - ylo) / (bottom - top))

    def screen(self, x, y):
        left, top, right, bottom = self.box
        (xlo, xhi), (ylo, yhi) = self.view
        return (left + (x - xlo) * (right - left) / (xhi - xlo),
                bottom - (y - ylo) * (bottom - top) / (yhi - ylo))


@dataclass(frozen=True, slots=True)
class LegendTrace:
    """Finite traced points sorted by x, with extrema lookup for placement."""

    x: Sequence[float]
    y: Sequence[float]
    baseline: float

    def extent_at(self, low, high):
        if high < self.x[0] or low > self.x[-1]:
            return None
        start = bisect_left(self.x, low)
        stop = bisect_right(self.x, high)
        values = self.y[max(0, start - 1):stop + 1]
        if hasattr(values, "min"):
            return float(values.min()), float(values.max())
        return min(values), max(values)


def _free_spans(top, bottom, blocked):
    cursor = top
    for start, stop in sorted(blocked):
        if start - 5 > cursor:
            yield cursor, min(bottom, start - 5)
        cursor = max(cursor, stop + 5)
        if cursor >= bottom:
            return
    yield cursor, bottom


def legend_box(viewport, legend, size, occupied, traces, baseline=None):
    """Find a visible box using measured text size and the traces in the viewport."""
    left, top, right, bottom = viewport.box
    left, top, right, bottom = left + 5, top + 5, right - 5, bottom - 5
    width, height = size
    max_x, max_y = right - width, bottom - height
    if max_x < left or max_y < top:
        return None
    ax, ay = legend.anchor
    if legend.position is not None:
        x, y = viewport.screen(*legend.position)
        x, y = min(max_x, max(left, x - ax * width)), min(max_y, max(top, y - ay * height))
    else:
        x, y = _automatic_box(viewport, legend.spectrum_id is None, baseline, width, height,
                              (left, top, max_x, bottom), occupied, traces)
    return x, y, x + width, y + height


def _automatic_box(viewport, common, baseline, width, height, bounds, occupied, traces):
    left, top, right, bottom = bounds
    preferred_top, preferred_bottom = top, bottom
    if not common and baseline is not None:
        above = min((trace.baseline for trace in traces if trace.baseline > baseline), default=None)
        if above is not None:
            preferred_top = max(top, viewport.screen(0., above)[1])
        preferred_bottom = min(bottom, viewport.screen(0., baseline)[1])
    target = top if common else preferred_bottom - height
    fallback = None
    for index in range(16):
        x = left + (right - left) * (index if common else 15 - index) / 15
        low, high = sorted((viewport.data(x, top)[0], viewport.data(x + width, top)[0]))
        blocked = []
        for trace in traces:
            extent = trace.extent_at(low, high)
            if extent is not None:
                blocked.append(tuple(sorted(viewport.screen(0., y)[1] for y in extent)))
        blocked.extend((y1, y2) for x1, y1, x2, y2 in occupied if x1 < x + width and x2 > x)
        for start, stop in _free_spans(top, bottom, blocked):
            lower, upper = max(start, preferred_top), min(stop, preferred_bottom)
            if upper - lower >= height:
                return x, lower if common else upper - height
            if stop - start >= height:
                y = min(stop - height, max(start, target))
                distance = abs(y - target)
                if fallback is None or distance < fallback[0]:
                    fallback = distance, x, y
    return fallback[1:] if fallback is not None else (right, top)
