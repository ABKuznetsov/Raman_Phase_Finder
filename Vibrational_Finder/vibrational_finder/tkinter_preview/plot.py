"""Tk Canvas spectrum renderer for the standalone frontend experiment."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterator
from math import ceil, floor, isfinite, log10
import tkinter as tk

from vibrational_finder.core.display import WindowRefreshRate
from vibrational_finder.core.plot_runtime import FrameLoop, MotionWindow, ScreenSeries, frame_rate_text
from vibrational_finder.interface_model.language import tr
from vibrational_finder.interface_model.plot_controls import ASPECT_RATIOS
from vibrational_finder.interface_model.plot_navigation import (
    EMPTY_X, bounded_axis, full_x_range, scroll_axis, zoom_axis,
)
from tkinter import ttk
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from vibrational_finder.plugin_api.background import SpectrumView
    from vibrational_finder.plugin_api.common import BandView
    from vibrational_finder.plugin_api.frontend import FrontendLayer
    from vibrational_finder.plugin_api.ui import ColorRGB


_PAPER = "#ffffff"
_AXIS = "#111111"
_TRACE = "#d81b60"
_OVERLAY = "#1a73e8"
_REFERENCE_COLORS = (_OVERLAY, "#a03384", "#008364", "#c45c00", "#6152bb")
_BAND = "#b71c1c"
_DEFAULT_TITLE = "Raman Phase Finder: spectrum and candidate markers"
_Axis = tuple[float, float]
_View = tuple[_Axis, _Axis]


class _Mark(NamedTuple):
    x: float
    y: float | None
    color: str
    label: str = ""
    label_only: bool = False


class _Series:
    def __init__(self, x: tuple[float, ...], y: tuple[float, ...], color: str):
        self.dashed = False
        self.ascends = all(x[i - 1] <= x[i] for i in range(1, len(x)))
        if not self.ascends and all(x[i - 1] >= x[i] for i in range(1, len(x))):
            x, y = x[::-1], y[::-1]
            self.ascends = True
        self.x, self.y, self.color = x, y, color
        self._screen: ScreenSeries | None = None
        self._can_sample = self.ascends

    def visible_points(self, lo: float, hi: float, pixels: int) -> Iterator[tuple[float, float]]:
        x, y = self.x, self.y
        if not x:
            return
        if self.ascends:
            if x[0] > hi or x[-1] < lo:
                return
            # Keep crossing segments continuous at both viewport edges.
            start = max(0, bisect_left(x, lo) - 1)
            end = min(len(x), bisect_right(x, hi) + 1)
        else:
            start, end = 0, len(x)
        bins = max(1, pixels)
        if end - start <= 4 * bins:
            for i in range(start, end):
                yield x[i], y[i]
            return
        if self._can_sample and self._screen is None:
            # Plugin polylines can contain vertical edges (duplicate X).
            self._can_sample = all(x[i - 1] < x[i] for i in range(1, len(x)))
            if self._can_sample:
                self._screen = ScreenSeries(x, y)
        if self._screen is not None:
            yield from self._screen.visible(lo, hi, bins).points
            return
        # Preserve the original traversal for non-monotone plugin polylines.
        step = ceil((end - start) / bins)
        for first in range(start, end, step):
            last = min(first + step, end) - 1
            low = high = first
            for i in range(first + 1, last + 1):
                if y[i] < y[low]:
                    low = i
                if y[i] > y[high]:
                    high = i
            for i in sorted({first, low, high, last}):
                yield x[i], y[i]

    def nearest_y(self, position: float) -> float:
        if self.ascends:
            i = bisect_left(self.x, position)
            candidates = range(max(0, i - 1), min(len(self.x), i + 1))
        else:
            candidates = range(len(self.x))
        return self.y[min(candidates, key=lambda i: abs(self.x[i] - position))]


def _padded(lo: float, hi: float) -> _Axis:
    pad = (hi - lo) * 0.04 if hi > lo else max(abs(lo), 1.0) * 0.05
    return lo - pad, hi + pad


def _ticks(lo: float, hi: float, target: int) -> Iterator[float]:
    raw = (hi - lo) / max(1, target)
    if raw <= 0 or not isfinite(raw):
        return
    decade = 10.0 ** floor(log10(raw))
    if decade == 0:
        return
    interval = next(factor * decade for factor in (1, 2, 2.5, 5, 10) if factor * decade >= raw)
    for i in range(ceil(lo / interval), floor(hi / interval) + 1):
        yield i * interval


def _color(color: ColorRGB | None) -> str:
    return _OVERLAY if color is None else f"#{color.red:02x}{color.green:02x}{color.blue:02x}"


class SpectrumPlot(ttk.Frame):
    """Tk-only spectrum view; wheel zooms, left-drag pans, double-click fits."""

    def __init__(self, parent: tk.Misc, *, on_cursor: Callable[[str], None] | None = None):
        super().__init__(parent)
        self._canvas = tk.Canvas(self, background=_PAPER, highlightthickness=0, width=520, height=350)
        self._canvas.pack(fill="both", expand=True)
        self._on_cursor = on_cursor
        self._title = _DEFAULT_TITLE
        self._spectrum: SpectrumView | None = None
        self._layers: tuple[FrontendLayer, ...] = ()
        self._experiment = True
        self._bands: tuple[BandView, ...] = ()
        self._series: list[_Series] = []
        self._workspace = None
        self._legend = []
        self._marks: list[_Mark] = []
        self._initial: _View = (EMPTY_X, (0.0, 1.0))
        self._view = self._initial
        self._drag: tuple[int, int, _View] | None = None
        self._trace_cache = None
        self.frame_rate = tk.StringVar(self)
        self._frames = FrameLoop(
            self._draw, self.after, self.after_cancel,
            refresh_rate=WindowRefreshRate(self.winfo_toplevel().winfo_id),
            on_rates=lambda rates: self.frame_rate.set(frame_rate_text(rates)),
        )
        canvas = self._canvas
        self._win32 = canvas.tk.call("tk", "windowingsystem") == "win32"
        canvas.bind("<Configure>", self._queue_draw)
        canvas.bind("<Motion>", self._motion)
        canvas.bind("<Leave>", lambda _event: self._report_cursor(""))
        canvas.bind("<ButtonPress-1>", self._start_pan)
        canvas.bind("<B1-Motion>", self._pan)
        canvas.bind("<ButtonRelease-1>", self._end_pan)
        canvas.bind("<Double-Button-1>", lambda _event: self.fit())
        canvas.bind("<MouseWheel>", self._wheel)
        self._aqua = canvas.tk.call("tk", "windowingsystem") == "aqua"
        if self._aqua:
            canvas.bind("<Shift-MouseWheel>", self._horizontal_wheel)
            if canvas.tk.call("info", "commands", "tk::PreciseScrollDeltas"):
                canvas.bind("<TouchpadScroll>", self._touchpad)
        canvas.bind("<Button-4>", self._wheel)
        canvas.bind("<Button-5>", self._wheel)

    show_grid = False
    reference_lines = ()
    _reference_profiles = ()
    _reference_colors = ()

    def set_grid(self, visible: bool) -> None:
        self.show_grid = visible
        self._queue_draw()

    def set_reference_lines(self, positions=()) -> None:
        lines = tuple(x for x in positions if isfinite(x))
        self._set_references(lines, (_OVERLAY,) * len(lines), ())

    def set_reference_cards(self, cards) -> None:
        from vibrational_finder.services.reference_card_io import is_raman_shift_unit

        lines, colors, profiles = [], [], []
        for i, card in enumerate(cards):
            color = _REFERENCE_COLORS[i % len(_REFERENCE_COLORS)]
            for line in card.bands:
                if isfinite(line.band.position):
                    lines.append(line.band.position)
                    colors.append(color)
            for profile in card.profiles:
                trace = profile.spectrum
                if trace is None or not trace.x or not is_raman_shift_unit(trace.x_unit):
                    continue
                low = min(trace.y)
                span = max(trace.y) - low or 1.0
                profiles.append(_Series(trace.x, tuple((y-low)/span for y in trace.y), color))
        self._set_references(tuple(lines), tuple(colors), tuple(profiles))

    def _set_references(self, lines, colors, profiles):
        self.reference_lines = lines
        self._reference_colors = colors
        self._reference_profiles = profiles
        if self._spectrum is None:
            self._fit_reference()
        else:
            self._queue_draw()

    def _fit_reference(self):
        ends = list(self.reference_lines)
        for series in self._reference_profiles:
            ends.extend((min(series.x), max(series.x)))
        axis = full_x_range(min(ends), max(ends)) if ends else EMPTY_X
        self._initial = (axis, _padded(0., 1.) if self._reference_profiles else (0., 1.))
        self.fit()

    def set_title(self, title: str) -> None:
        title = title or _DEFAULT_TITLE
        if title != self._title:
            self._title = title
            self._queue_draw()

    def set_spectrum(self, spectrum: SpectrumView | None, bands: tuple[BandView, ...] | None = None,
                     layers: tuple[FrontendLayer, ...] = (), *, experiment=True, workspace=None, original=None) -> None:
        bands = bands or ()
        new_trace = spectrum != self._spectrum
        new_fit = (any(layer.id == "raman.phase.residual" for layer in layers)
                   and not any(layer.id == "raman.phase.residual" for layer in self._layers))
        if (not new_trace and bands == self._bands and layers == self._layers and experiment == self._experiment
                and workspace == self._workspace):
            return
        if workspace and self._workspace and workspace.traces != self._workspace.traces:
            new_fit = True
        self._workspace = workspace
        self._legend.clear()
        self._experiment = experiment
        self._spectrum, self._bands, self._layers = spectrum, bands, layers
        self._series.clear()
        self._marks.clear()
        if spectrum is not None:
            black = workspace and workspace.black
            main = _Series(spectrum.x, spectrum.y, "#000000" if black else _TRACE)
            if experiment:
                self._series.append(main)
            xlo, xhi = min(main.x), max(main.x)
            if workspace and workspace.traces:
                if experiment:
                    self._legend.append((workspace.traces[0].name, main.color))
                for i, trace in enumerate(workspace.traces[1:]):
                    color = "#000000" if black else _REFERENCE_COLORS[i % len(_REFERENCE_COLORS)]
                    ys = tuple(y + trace.offset for y in trace.spectrum.y)
                    self._series.append(_Series(trace.spectrum.x, ys, color))
                    self._legend.append((trace.name, color))
                    xlo, xhi = min(xlo, min(trace.spectrum.x)), max(xhi, max(trace.spectrum.x))
            low, span = 0., 1.
            if original and workspace and workspace.normalized:
                low = min(original.y)
                span = max(original.y) - low or 1.

            def intensity(y):
                return (y - low) / span if y is not None else None
            for band in bands:
                if xlo <= band.position <= xhi:
                    self._marks.append(_Mark(band.position, main.nearest_y(band.position), _BAND))
            for layer in layers:
                data = layer.data
                if (data.x_unit, data.y_unit) != (spectrum.x_unit, spectrum.y_unit):
                    continue
                for curve in data.curves:
                    if curve.points:
                        xs, ys = zip(*curve.points)
                        baseline = 0. if layer.id == "raman.phase.residual" else low
                        line = _Series(xs, tuple((y - baseline) / span for y in ys), _color(curve.color))
                        line.dashed = layer.id == 'raman.phase.residual'
                        self._series.append(line)
                self._marks.extend(_Mark(m.x, intensity(m.y), _color(m.color), m.label) for m in data.markers)
                self._marks.extend(_Mark(m.x, intensity(m.y), _color(m.color), m.text, True) for m in data.labels)
        if self._series:
            self._initial = (
                full_x_range(xlo, xhi),
                _padded(min(min(s.y) for s in self._series), max(max(s.y) for s in self._series)),
            )
        elif spectrum is not None:
            self._initial = (full_x_range(xlo, xhi), _padded(min(main.y), max(main.y)))
        else:
            self._fit_reference()
            return
        if new_trace or new_fit:
            self.fit()
        else:
            self._queue_draw()

    def fit(self) -> None:
        self._drag = None
        self._view = self._initial
        self._queue_draw()

    def destroy(self) -> None:
        self._frames.close()
        super().destroy()

    def _queue_draw(self, _event: tk.Event | None = None) -> None:
        self._frames.request()

    def _navigate(self, view: _View) -> None:
        if view != self._view:
            self._view = view
            self._queue_draw()

    def _box(self) -> tuple[int, int, int, int]:
        left, top, right, bottom = 66, 35, self._canvas.winfo_width() - 12, self._canvas.winfo_height() - 54
        aspect = ASPECT_RATIOS.get(self._workspace.aspect) if self._workspace else None
        if aspect and right > left and bottom > top:
            dx = max(0, round((right - left - (bottom - top) * aspect) / 2))
            dy = max(0, round((bottom - top - (right - left) / aspect) / 2))
            left, top, right, bottom = left + dx, top + dy, right - dx, bottom - dy
        return left, top, right, bottom

    def _fractions(self, event: tk.Event) -> tuple[float, float] | None:
        left, top, right, bottom = self._box()
        if left <= event.x < right and top <= event.y < bottom:
            return (event.x - left) / (right - left), (bottom - event.y) / (bottom - top)
        return None

    def _report_cursor(self, text: str) -> None:
        if self._on_cursor is not None:
            self._on_cursor(text)

    def _motion(self, event: tk.Event) -> None:
        fractions = self._fractions(event)
        if self._spectrum is None or fractions is None:
            self._report_cursor("")
            return
        (xlo, xhi), (ylo, yhi) = self._view
        x = xlo + fractions[0] * (xhi - xlo)
        y = ylo + fractions[1] * (yhi - ylo)
        self._report_cursor(f"x: {x:.7g} {self._spectrum.x_unit}   y: {y:.7g} {self._spectrum.y_unit}".rstrip())

    def _start_pan(self, event: tk.Event) -> None:
        if self._fractions(event) is not None:
            self._drag = event.x, event.y, self._view

    def _end_pan(self, _event: tk.Event) -> None:
        self._drag = None

    def _pan(self, event: tk.Event) -> None:
        if self._drag is not None:
            anchor_x, anchor_y, ((xlo, xhi), (ylo, yhi)) = self._drag
            left, top, right, bottom = self._box()
            if right > left and bottom > top:
                dx = (anchor_x - event.x) * (xhi - xlo) / (right - left)
                dy = (event.y - anchor_y) * (yhi - ylo) / (bottom - top)
                self._navigate((bounded_axis(xlo + dx, xhi - xlo, self._initial[0]),
                                bounded_axis(ylo + dy, yhi - ylo, self._initial[1])))
        self._motion(event)

    def _touchpad(self, event: tk.Event) -> str | None:
        deltas = self._canvas.tk.call("tk::PreciseScrollDeltas", event.delta)
        return self._scroll(event, *map(int, self._canvas.tk.splitlist(deltas)))

    def _horizontal_wheel(self, event: tk.Event) -> str | None:
        return self._scroll(event, event.delta * 8, 0)

    def _scroll(self, event: tk.Event, dx: float, dy: float) -> str | None:
        fractions = self._fractions(event)
        if fractions is None:
            return None
        left, _, right, _ = self._box()
        axis, y = self._view
        scale = (axis[1] - axis[0]) / (right - left)
        self._navigate((scroll_axis(axis, self._initial[0], fractions[0], scale, dx, dy), y))
        self._motion(event)
        return "break"

    def _wheel(self, event: tk.Event) -> str | None:
        if self._aqua and event.num not in (4, 5):
            return self._scroll(event, 0, max(-60, min(60, event.delta * 6)))
        fractions = self._fractions(event)
        if fractions is None:
            return None
        if event.num == 4 or event.delta > 0:
            factor = 0.84
        elif event.num == 5 or event.delta < 0:
            factor = 1 / 0.84
        else:
            return None
        self._navigate((zoom_axis(self._view[0], fractions[0], factor, self._initial[0]),
                        zoom_axis(self._view[1], fractions[1], factor, self._initial[1])))
        self._motion(event)
        return "break"

    def _reuse_traces(self, series, box) -> bool:
        if self._trace_cache is None or self._view == self._initial:
            return False
        window, previous, old_box, old_series = self._trace_cache
        left, top, right, bottom = box
        (xlo, xhi), (ylo, yhi) = self._view
        if box != old_box or series != old_series or not window.covers(xlo, xhi, right - left):
            return False
        (a, b), (c, d) = previous
        x_scale = (b - a) / (xhi - xlo)
        y_scale = (d - c) / (yhi - ylo)
        # Transform from the last drawn view straight to the latest pointer position.
        canvas = self._canvas
        canvas.delete("!motion-trace")
        if x_scale != 1. or y_scale != 1.:
            canvas.scale("motion-trace", left, bottom, x_scale, y_scale)
        canvas.move("motion-trace", (a - xlo) * (right - left) / (xhi - xlo),
                    (ylo - c) * (bottom - top) / (yhi - ylo))
        self._trace_cache = window, self._view, box, series
        return True

    def _draw(self) -> None:
        canvas = self._canvas
        box = self._box()
        left, top, right, bottom = box
        series_to_draw = tuple(self._series) if self._spectrum is not None else self._reference_profiles
        reuse = self._reuse_traces(series_to_draw, box)
        if not reuse:
            canvas.delete("all")
            self._trace_cache = None
        if right <= left + 10 or bottom <= top + 10:
            return
        (xlo, xhi), (ylo, yhi) = self._view
        width, height = right - left, bottom - top

        def sx(value: float) -> float:
            return left + (value - xlo) / (xhi - xlo) * width

        def sy(value: float) -> float:
            return bottom - (value - ylo) / (yhi - ylo) * height

        if self.show_grid:
            for x in _ticks(xlo, xhi, width // 76):
                canvas.create_line(sx(x), top, sx(x), bottom, fill="#e1e4eb", tags=("grid",))
            for y in _ticks(ylo, yhi, height // 41):
                canvas.create_line(left, sy(y), right, sy(y), fill="#e1e4eb", tags=("grid",))
        for position, color in zip(self.reference_lines, self._reference_colors):
            if xlo <= position <= xhi:
                px = max(left + 2, min(right - 1, sx(position)))
                canvas.create_line(px, top, px, bottom, fill=color, tags=("reference",))
        if reuse:
            canvas.tag_raise("motion-trace")
        else:
            window = MotionWindow(xlo, xhi, width)
            if self._view != self._initial:
                window = MotionWindow.around(xlo, xhi, width)
                self._trace_cache = window, self._view, box, series_to_draw
            for i, series in enumerate(series_to_draw):
                points = series.visible_points(window.left, window.right, window.pixels)
                coords = [p for x, y in points for p in (sx(x), sy(y))]
                tag = "reference-profile" if self._spectrum is None else ("spectrum-trace" if i == 0 else "plugin-curve")
                if len(coords) >= 4:
                    # Win32 stalls on long thick polylines. Share one endpoint
                    # so round caps meet, and keep dashed paths continuous.
                    split = self._win32 and not series.dashed
                    step = 2 * 128 if split else len(coords)
                    for start in range(0, len(coords) - 2, step):
                        canvas.create_line(*coords[start:start + step + 2], fill=series.color, width=1.6,
                                           capstyle=tk.ROUND if split else tk.BUTT,
                                           joinstyle=tk.BEVEL if split else tk.ROUND,
                                           tags=(tag, "motion-trace"),
                                           dash=(6, 3) if series.dashed else ())
                elif len(coords) == 2:
                    self._trace_cache = None  # A marker has a fixed radius in screen pixels.
                    x, y = coords
                    canvas.create_oval(x - 2, y - 2, x + 2, y + 2, fill=series.color, outline="", tags=(tag,))
        for mark in self._marks:
            if not xlo <= mark.x <= xhi or (mark.y is not None and not ylo <= mark.y <= yhi):
                continue
            x = sx(mark.x)
            y = sy(mark.y) if mark.y is not None else top + 6
            if mark.y is None:
                canvas.create_line(x, top, x, bottom, fill=mark.color, dash=(3, 3))
            elif not mark.label_only:
                canvas.create_oval(x - 3.5, y - 3.5, x + 3.5, y + 3.5, fill=mark.color, outline="")
            if mark.label:
                canvas.create_text(x + 5, y + 1, anchor="nw", text=mark.label, fill=mark.color, font=("TkDefaultFont", 9))

        # Canvas items have no per-item rectangular clip. Paint the four white
        # margins over the data before drawing axes, labels and title.
        full_width, full_height = canvas.winfo_width(), canvas.winfo_height()
        for rect in ((0, 0, full_width, top), (0, top, left, bottom),
                     (right, top, full_width, bottom), (0, bottom, full_width, full_height)):
            canvas.create_rectangle(*rect, fill=_PAPER, outline="")
        canvas.create_line(left, top, left, bottom, right, bottom, fill=_AXIS, width=1.2)
        for x in _ticks(xlo, xhi, width // 76):
            px = sx(x)
            canvas.create_line(px, bottom, px, bottom + 5, fill=_AXIS)
            canvas.create_text(px, bottom + 8, anchor="n", text=f"{x:.6g}", fill=_AXIS, font=("TkDefaultFont", 10))
        for y in _ticks(ylo, yhi, height // 41):
            py = sy(y)
            canvas.create_line(left - 5, py, left, py, fill=_AXIS)
            canvas.create_text(left - 8, py, anchor="e", text=f"{y:.6g}", fill=_AXIS, font=("TkDefaultFont", 10))
        x_unit = self._spectrum.x_unit if self._spectrum else "cm⁻¹"
        y_unit = self._spectrum.y_unit if self._spectrum else "a.u."
        x_unit = "cm⁻¹" if x_unit == "cm-1" else x_unit
        x_label = "Raman shift" + (f" ({x_unit})" if x_unit else "")
        y_label = "Intensity" + (f" ({y_unit})" if y_unit else "")
        canvas.create_text((left + right) / 2, bottom + 37, text=x_label, fill=_AXIS, font=("TkDefaultFont", 12))
        canvas.create_text(15, (top + bottom) / 2, text=y_label, angle=90, fill=_AXIS, font=("TkDefaultFont", 12))
        title = tr(_DEFAULT_TITLE) if self._title == _DEFAULT_TITLE else self._title
        canvas.create_text((left + right) / 2, 17, text=title, fill=_AXIS, font=("TkDefaultFont", 13))
        if self._legend and width > 200:
            for index, (label, color) in enumerate(self._legend[:max(1, height // 64)]):
                y = bottom - 14 - index * 23
                if len(self._legend) == 1:
                    y = max(top + 14, min(bottom - 14, sy(self._series[0].nearest_y(xhi)) - 24))
                name = label if len(label) <= 26 else label[:25] + "…"
                item = canvas.create_text(right - 8, y, text=name, anchor="e", fill=color,
                                          font=("TkDefaultFont", 9))
                bounds = canvas.bbox(item)
                if bounds:
                    x1, y1, x2, y2 = bounds
                    border = canvas.create_rectangle(x1-3, y1-2, x2+3, y2+2, outline=color, fill=_PAPER)
                    canvas.tag_lower(border, item)
        if self._spectrum is None and not self.reference_lines and not self._reference_profiles:
            canvas.create_text((left + right) / 2, (top + bottom) / 2, text=tr("No spectrum selected"), fill="#6b7280")
