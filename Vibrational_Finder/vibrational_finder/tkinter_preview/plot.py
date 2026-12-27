"""Tk Canvas spectrum renderer for the standalone frontend experiment."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from itertools import pairwise
from math import ceil, isfinite
from tkinter import font as tkfont
import tkinter as tk

from vibrational_finder.band_plot import (
    BAND_FILL, BAND_LINE, BAND_PREVIEW_FILL, BAND_PREVIEW_LINE, PlotBandDrag, band_plot_menu, label_patch, layout_labels,
    measured_band_hit, measured_band_size, place_mode_label,
)
from vibrational_finder.core.display import WindowRefreshRate
from vibrational_finder.core.plot_runtime import (
    FrameLoop, MotionWindow, ScreenSeries, SpectrumRuler, frame_rate_text, sample_range,
)
from vibrational_finder.interface_model.language import tr
from vibrational_finder.plot_legends import LegendViewport
from vibrational_finder.plugin_api.plot_bands import BandLabelView, BandPlotView
from vibrational_finder.plugin_api.frontend import MOVE_PLOT_BAND
from vibrational_finder.interface_model.plugin_presentation import PlotTableSelection, ROW_HIGHLIGHT, plot_label_text
from vibrational_finder.plot_projection import SPECTRUM_OVERLAY_COLORS, offset_intensities
from vibrational_finder.plot_settings import (
    plot_axis_label, plot_tick_levels, plot_axis_value, plot_style_from_view_settings, wavelength_tick_labels,
)
from vibrational_finder.plot_view_commands import resolve_plot_view_settings
from vibrational_finder.interface_model.plot_navigation import (
    PanGesture, PlotNavigation, ViewRange, ZoomGesture, full_view, full_x_range, merge_limits, pointer_fraction,
)
from tkinter import ttk
from typing import TYPE_CHECKING, NamedTuple

from .plot_legends import CanvasLegends

if TYPE_CHECKING:
    from vibrational_finder.plugin_api.background import SpectrumView
    from vibrational_finder.plugin_api.frontend import FrontendLayer
    from vibrational_finder.plugin_api.ui import ColorRGB


_PAPER = "#ffffff"
_AXIS = "#111111"
_TRACE = "#d81b60"
_OVERLAY = "#1a73e8"
_REFERENCE_COLORS = (_OVERLAY, "#a03384", "#008364", "#c45c00", "#6152bb")
_DEFAULT_TITLE = "Raman Phase Finder: spectrum and candidate markers"
_LAYER_VISIBILITY = {
    "spectrum-trace": "layer_observed_visible",
    "processed-spectrum": "layer_total_profile_visible",
    "background-profile": "layer_background_visible",
    "reference-profile": "layer_phase_profiles_visible",
    "reference": "layer_phase_ticks_visible",
    "reference-ticks": "layer_reference_bottom_ticks_visible",
    "reference-marker": "layer_coverage_markers_visible",
    "reference-positions": "layer_peak_labels_visible",
    "reference-modes": "layer_reference_mode_labels_visible",
    "reference-assignments": "layer_reference_assignment_labels_visible",
    "unassigned-bands": "layer_unknown_peaks_visible",
}


class _Mark(NamedTuple):
    x: float
    y: float | None
    color: str
    label: str = ""
    label_only: bool = False
    layer: str = "spectrum-mark"


class _Series:
    def __init__(self, x: tuple[float, ...], y: tuple[float, ...], color: str, *, layer="spectrum-trace"):
        self.dashed = False
        self.layer = layer
        self.ascends = all(x[i - 1] <= x[i] for i in range(1, len(x)))
        if not self.ascends and all(x[i - 1] >= x[i] for i in range(1, len(x))):
            x, y = x[::-1], y[::-1]
            self.ascends = True
        self.x, self.y, self.color = x, y, color
        self.x_extent = ((x[0], x[-1]) if self.ascends else (min(x), max(x))) if len(x) else None
        self.y_extent = (min(y), max(y)) if len(y) else None
        self._screen: ScreenSeries | None = None
        self._can_sample = self.ascends
        self.label = ""

    def screen(self):
        if self._can_sample and self._screen is None:
            # Plugin polylines can contain vertical edges (duplicate X).
            self._can_sample = all(a < b for a, b in pairwise(self.x))
            if self._can_sample:
                self._screen = ScreenSeries(self.x, self.y)
        return self._screen

    def visible_points(self, lo: float, hi: float, pixels: int, *, full: bool = False) -> Iterator[tuple[float, float]]:
        x, y = self.x, self.y
        if not x:
            return
        if self.ascends:
            if x[0] > hi or x[-1] < lo:
                return
            span = sample_range(x, lo, hi)
            start, end = span.start, span.stop
        else:
            start, end = 0, len(x)
        bins = max(1, pixels)
        if full or end - start <= 4 * bins:
            for i in range(start, end):
                yield x[i], y[i]
            return
        screen = self.screen()
        if screen is not None:
            yield from screen.visible(lo, hi, bins).points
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



def _color(color: ColorRGB | str | None) -> str:
    if isinstance(color, str):
        return color
    return _OVERLAY if color is None else f"#{color.red:02x}{color.green:02x}{color.blue:02x}"


class SpectrumPlot(ttk.Frame):
    """Tk-only spectrum view; drag zooms, Shift-drag pans, double-click fits."""

    def __init__(self, parent: tk.Misc, *, on_cursor: Callable[[str], None] | None = None,
                 on_legend_move=None, on_band_select=None, on_band_edit=None):
        super().__init__(parent)
        self._canvas = tk.Canvas(self, background=_PAPER, highlightthickness=0, width=520, height=350)
        self._canvas.pack(fill="both", expand=True)
        self._on_cursor = on_cursor
        self._ruler = SpectrumRuler()
        self._appearance = resolve_plot_view_settings({})
        self._wavelength = None
        self._kind = "raman"
        self._cursor_x = None
        self._set_plot_colors()
        self._title = _DEFAULT_TITLE
        self._spectrum: SpectrumView | None = None
        self._layers: tuple[FrontendLayer, ...] = ()
        self._row_links = {}
        self._mode_labels = []
        self._row_label_hits = {}
        self._row_press = None
        self._experiment = True
        self._axis_preview = False
        self._band_plot = BandPlotView()
        self._band_revision = 0
        self._band_pressed = None
        self._band_hits = ()
        self._on_band_select = on_band_select
        self._on_band_edit = on_band_edit
        self._band_drag: PlotBandDrag | None = None
        self._band_drag_x: float | None = None
        self._annotations: list[tuple[BandLabelView, str]] = []
        self._band_font = tkfont.Font(root=self, font=("TkDefaultFont", 9))
        self._band_label_widths = {}
        self._label_hits = []
        self._label_drag = None
        self.on_label_edit = None
        self._series: list[_Series] = []
        self._workspace = None
        self.legends = CanvasLegends(self._canvas, self._queue_draw, on_legend_move)
        self._marks: list[_Mark] = []
        self._navigation = PlotNavigation()
        self._view = self._navigation.full
        self._measurement_x = self._measurement_y = None
        self._drag: PanGesture | ZoomGesture | None = None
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
        canvas.bind("<Leave>", self._leave)
        canvas.bind("<ButtonPress-1>", self._start_pan)
        canvas.bind("<B1-Motion>", self._pan)
        canvas.bind("<ButtonRelease-1>", self._end_pan)
        canvas.bind("<Double-Button-1>", self._double_click)
        canvas.bind("<MouseWheel>", self._wheel)
        canvas.bind("<Shift-MouseWheel>", self._horizontal_wheel)
        self._aqua = canvas.tk.call("tk", "windowingsystem") == "aqua"
        if self._aqua:
            if canvas.tk.call("info", "commands", "tk::PreciseScrollDeltas"):
                canvas.bind("<TouchpadScroll>", self._touchpad)
        canvas.bind("<Button-4>", self._wheel)
        canvas.bind("<Button-5>", self._wheel)
        canvas.bind("<Shift-Button-4>", self._horizontal_wheel)
        canvas.bind("<Shift-Button-5>", self._horizontal_wheel)

    reference_lines = ()
    _reference_profiles = ()
    _reference_colors = ()

    def bind_context_menu(self, callback):
        self._canvas.bind("<Button-3>", callback)

    def _plot_x(self, pixel_x):
        left, _top, right, _bottom = self._box()
        low, high = self._view[0]
        return low + (pixel_x - left) * (high - low) / (right - left) if right > left else low

    def band_menu_at(self, x, y):
        if pointer_fraction((x, y), self._box()) is None or self.legends.hit(x, y):
            return None
        return band_plot_menu(self._band_plot, measured_band_hit(self._band_hits, x, y), self._plot_x(x))

    def set_grid(self, visible: bool) -> None:
        self._apply_appearance(replace(self._appearance, grid_visible=visible), self._wavelength, self._kind)

    def set_appearance(self, stored, *, wavelength=None, kind="raman") -> None:
        self._apply_appearance(resolve_plot_view_settings(stored), wavelength, kind)

    def _apply_appearance(self, settings, wavelength, kind):
        if (settings, wavelength, kind) == (self._appearance, self._wavelength, self._kind):
            return
        self._appearance, self._wavelength, self._kind = settings, wavelength, kind
        self._set_plot_colors()
        self._trace_cache = None
        self._refresh_navigation(refit=self._view == self._navigation.full)

    def _setting_color(self, name, fallback):
        value = getattr(self._appearance, name) or fallback
        try:
            self._canvas.winfo_rgb(value)
        except tk.TclError:
            return fallback
        return value

    def _set_plot_colors(self):
        self._paper = _PAPER
        self._axis_color = self._setting_color("axis_color", _AXIS)
        self._title_color = self._setting_color("title_color", _AXIS)
        self._legend_color = self._setting_color("legend_color", _AXIS)
        self._border_color = self._setting_color("plot_border_color", _AXIS)
        self._observed_color = self._setting_color("observed_color", _TRACE)
        self._processed_color = self._setting_color("calculated_color", "#0b8043")
        self._background_color = self._setting_color("background_color", "#9aa0a6")
        self._ref_color = self._setting_color("reference_color", _OVERLAY)
        self._style = plot_style_from_view_settings(self._appearance)
        paper = self._canvas.winfo_rgb(self._paper)
        grid = self._canvas.winfo_rgb(self._setting_color("grid_color", "#8f969e"))
        alpha = self._appearance.grid_alpha
        self._grid_color = "#%02x%02x%02x" % tuple(
            round(((1 - alpha) * back + alpha * front) / 257) for back, front in zip(paper, grid))
        self._canvas.configure(background=self._paper)

    def set_reference_lines(self, positions=()) -> None:
        self._reference_cards = ()
        lines = tuple(x for x in positions if isfinite(x))
        self._set_references(lines, (_OVERLAY,) * len(lines), ())

    def set_reference_cards(self, cards) -> None:
        cards = tuple(cards)
        if cards == getattr(self, "_reference_cards", ()):
            return
        self._reference_cards = cards
        self._render_reference_cards()

    def _render_reference_cards(self) -> None:
        from vibrational_finder.interface_model.reference_browsing import (
            REFERENCE_PREVIEW_COLOR, reference_preview, reference_preview_y,
        )

        lines, colors, profiles = [], [], []
        measured = self._spectrum.y if self._spectrum is not None else ()
        for i, card in enumerate(self._reference_cards):
            color = REFERENCE_PREVIEW_COLOR if not i else _REFERENCE_COLORS[i % len(_REFERENCE_COLORS)]
            preview = reference_preview(card)
            lines.extend(preview.positions)
            colors.extend((color,) * len(preview.positions))
            profiles.extend(_Series(x, reference_preview_y(y, measured), color, layer="reference-profile")
                            for x, y in preview.profiles)
        self._set_references(tuple(lines), tuple(colors), tuple(profiles))

    def _set_references(self, lines, colors, profiles):
        self.reference_lines = lines
        self._reference_colors = colors
        self._reference_profiles = profiles
        self._refresh_navigation(refit=self._spectrum is None or self._view == self._navigation.full)

    def _shown_series(self):
        preview = self._reference_profiles if not self._axis_preview and self._appearance.layer_preview_peak_positions_visible else ()
        return tuple(series for series in (*self._series, *preview) if self._layer_visible(series.layer))

    def _reference_lines_visible(self):
        return bool(self.reference_lines and not self._axis_preview
                    and self._appearance.layer_preview_peak_positions_visible and self._appearance.layer_phase_ticks_visible)

    def _refresh_navigation(self, *, refit=False, x_only=False):
        series = self._shown_series()
        marks = tuple(mark for mark in self._marks if not mark.label_only and self._layer_visible(mark.layer))
        lines = self.reference_lines if self._reference_lines_visible() else ()
        x = self._measurement_x
        y_ranges = [trace.y_extent for trace in series]
        y_ranges.extend((mark.y, mark.y) for mark in marks if mark.y is not None)
        if x is None:
            x_ranges = [trace.x_extent for trace in series]
            x_ranges.extend((mark.x, mark.x) for mark in marks)
            if lines:
                x_ranges.append((min(lines), max(lines)))
                y_ranges.append((0., 1.))
            limits = merge_limits(x_ranges)
            if limits is not None:
                x = full_x_range(*limits)
        y = merge_limits(y_ranges) or self._measurement_y
        if self._spectrum is None and y and any(m.label_only and m.layer == "plugin-mark" for m in self._marks):
            y = (y[0], y[1] + .09 * (y[1] - y[0]))
        navigation = PlotNavigation(full_view(x, y))
        if navigation != self._navigation or refit:
            self._cancel_navigation()
            self._navigation = navigation
        self._view = navigation.full if refit else navigation.retain(self._view, x_only=x_only)
        self._queue_draw()

    def export_eps(self, path):
        self._canvas.update_idletasks()
        self._draw()
        self._canvas.delete("plot-cursor")
        try:
            self._canvas.postscript(file=str(path), colormode="color")
        finally:
            self._draw_cursor()

    def capture_figure(self):
        from .figure_capture import FigureCapture

        self._canvas.update_idletasks()
        width, height = self._canvas.winfo_width(), self._canvas.winfo_height()
        if min(width, height) <= 1:
            raise ValueError("Show the spectrum plot before exporting.")
        capture = FigureCapture(self._canvas, width, height)
        self._draw(capture)
        return capture.figure

    def set_title(self, title: str) -> None:
        title = title or _DEFAULT_TITLE
        if title != self._title:
            self._title = title
            self._queue_draw()

    def set_band_plot(self, model: BandPlotView, revision: int) -> None:
        self._band_revision = revision
        if model != self._band_plot:
            if self._band_pressed is not None:
                self._drag = None
            self._band_pressed = self._band_drag = self._band_drag_x = None
            self._band_plot = model
            self._band_hits = ()
            self._band_label_widths.clear()
            self._queue_draw()

    def set_spectrum(self, spectrum: SpectrumView | None, layers: tuple[FrontendLayer, ...] = (), *,
                     experiment=True, workspace=None, original=None, axis_preview=False) -> None:
        new_trace = spectrum != self._spectrum
        phase_plot = any(layer.id == "raman.phase.components" for layer in layers)
        new_fit = phase_plot != any(layer.id == "raman.phase.components" for layer in self._layers)
        current = self._workspace
        if (not new_trace and layers == self._layers and experiment == self._experiment
                and axis_preview == self._axis_preview
                and (workspace is current or workspace is not None and current is not None
                     and (workspace.mode, workspace.traces, workspace.black, workspace.normalized) ==
                         (current.mode, current.traces, current.black, current.normalized))):
            self._workspace = workspace
            return
        rescaled = False
        if workspace and current:
            rescaled = (workspace.mode == current.mode
                        and (workspace.normalized, workspace.offset) != (current.normalized, current.offset)
                        and tuple(trace.id for trace in workspace.traces) == tuple(trace.id for trace in current.traces))
            new_fit = new_fit or workspace.mode != current.mode or workspace.traces != current.traces
        replacing = next((layer for layer in layers if layer.replaces_trace and layer.data.curves
                          and layer.data.curves[0].points and spectrum is not None
                          and (layer.data.x_unit, layer.data.y_unit) == (spectrum.x_unit, spectrum.y_unit)), None)
        if replacing or any(layer.replaces_trace for layer in self._layers):
            new_fit = True
        self._workspace = workspace
        self._axis_preview = axis_preview
        legend_series = {}
        was_fitted = self._view == self._navigation.full
        self._experiment = experiment
        self._spectrum, self._layers = spectrum, layers
        for key, (data, _, _) in tuple(self._row_links.items()):
            if not any(layer.id == key and layer.data is data for layer in layers):
                del self._row_links[key]
        self._row_press = None
        if new_trace and getattr(self, "_reference_cards", ()):
            self._render_reference_cards()
        self._leave(None)
        self._series.clear()
        self._marks.clear()
        self._mode_labels.clear()
        self._row_label_hits.clear()
        self._annotations.clear()
        self._band_label_widths.clear()
        if spectrum is not None:
            black = workspace and workspace.black
            xs, ys = spectrum.x, spectrum.y
            low, span = 0., 1.
            if replacing:
                xs, ys = zip(*replacing.data.curves[0].points)
            if original and workspace and workspace.normalized:
                source = ys if replacing else original.y
                low = min(source)
                span = max(source) - low or 1.
                if replacing:
                    ys = tuple((y - low) / span for y in ys)
            main = _Series(xs, ys, "#000000" if black else _TRACE,
                           layer="processed-spectrum" if replacing else "spectrum-trace")
            if experiment:
                self._series.append(main)
            xlo, xhi = main.x_extent
            ylo, yhi = main.y_extent
            if workspace and workspace.traces:
                if experiment and not replacing:
                    legend_series[workspace.traces[0].id] = main
                for i, trace in enumerate(workspace.traces[1:]):
                    color = "#000000" if black else SPECTRUM_OVERLAY_COLORS[i % len(SPECTRUM_OVERLAY_COLORS)]
                    ys = offset_intensities(trace.spectrum.y, trace.offset)
                    series = _Series(trace.spectrum.x, ys, color)
                    self._series.append(series)
                    legend_series[trace.id] = series
                    xlo, xhi = min(xlo, series.x_extent[0]), max(xhi, series.x_extent[1])
                    ylo, yhi = min(ylo, series.y_extent[0]), max(yhi, series.y_extent[1])

        else:
            low, span = 0., 1.
        self._set_layers(layers, replacing, spectrum, low, span)
        if workspace is not None:
            for trace in workspace.traces:
                self._set_layers(trace.reference_layers, None, trace.spectrum, 0., 1.)
        self.legends.set_traces(legend_series)
        if spectrum is not None:
            self._measurement_x, self._measurement_y = full_x_range(xlo, xhi), (ylo, yhi)
        else:
            self._measurement_x = self._measurement_y = None
        self._refresh_navigation(refit=was_fitted or (new_trace or new_fit) and not rescaled,
                                 x_only=phase_plot or rescaled)

    def _set_layers(self, layers, replacing, spectrum, low, span):
        def intensity(y):
            return (y - low) / span if y is not None else None

        for layer in layers:
            if layer is replacing:
                continue
            data = layer.data
            if spectrum is not None and (data.x_unit, data.y_unit) != (spectrum.x_unit, spectrum.y_unit):
                continue
            for curve in data.curves:
                if curve.points:
                    xs, ys = zip(*curve.points)
                    tag = self._curve_layer(layer.id, curve.label)
                    line = _Series(xs, tuple(intensity(y) for y in ys), _color(curve.color), layer=tag)
                    line.dashed = layer.id == "raman.phase.residual"
                    line.label = curve.label
                    self._series.append(line)
            tag = layer.id.removeprefix("raman.reference.") if layer.id.startswith("raman.reference.") else "plugin-mark"
            self._marks.extend(_Mark(m.x, intensity(m.y), _color(m.color), m.label, layer=tag) for m in data.markers)
            if layer.annotations:
                self._annotations.extend((replace(label, y=intensity(label.y)), tag) for label in layer.annotations)
            else:
                labels = {}
                for index, m in enumerate(data.labels):
                    if m.mode:
                        self._mode_labels.append((layer.id, index, m, intensity(m.y)))
                        continue
                    labels.setdefault((m.x, intensity(m.y), _color(m.color)), []).append(m.text)
                self._marks.extend(_Mark(*anchor, "\n".join(lines), True, tag) for anchor, lines in labels.items())

    @staticmethod
    def _curve_layer(layer_id, label):
        if layer_id.startswith("raman.reference."):
            return layer_id.removeprefix("raman.reference.")
        if layer_id == "raman.background.baseline" or label == "background" or label.startswith("subtraction-background"):
            return "background-profile"
        if layer_id.startswith(("raman.processing.", "raman.background.")):
            return "processed-spectrum"
        return "plugin-curve"

    def _cancel_navigation(self):
        self._drag = None
        self._canvas.delete("zoom-selection")

    def fit(self) -> None:
        self._cancel_navigation()
        self._navigate(self._navigation.full)

    @property
    def view_range(self):
        return self._view

    def restore_view(self, view):
        self._navigate(self._navigation.retain(view))

    def destroy(self) -> None:
        self._frames.close()
        super().destroy()

    def _queue_draw(self, _event: tk.Event | None = None) -> None:
        self._frames.request()

    def _navigate(self, view: ViewRange) -> None:
        if view != self._view:
            self._view = view
            self._queue_draw()

    def _box(self) -> tuple[int, int, int, int]:
        settings = self._appearance

        def margin(side, vertical=False):
            if not getattr(settings, f"{side}_axis_visible"):
                return 12
            label = settings.label_font_size * 2 if getattr(settings, f"{side}_axis_label_visible") else 0
            values = (settings.tick_font_size * (4 if vertical else 2)
                      if getattr(settings, f"{side}_axis_values_visible") else 0)
            return max(12, label + values + settings.tick_length + 11)

        left = margin("left", True)
        top = margin("top") + (settings.title_font_size * 2 + 5 if settings.title_visible else 0)
        right = self._canvas.winfo_width() - margin("right", True)
        bottom = self._canvas.winfo_height() - margin("bottom")
        aspect = settings.aspect_ratio
        if aspect and right > left and bottom > top:
            dx = max(0, round((right - left - (bottom - top) * aspect) / 2))
            dy = max(0, round((bottom - top - (right - left) / aspect) / 2))
            left, top, right, bottom = left + dx, top + dy, right - dx, bottom - dy
        return left, top, right, bottom

    def _fractions(self, event: tk.Event) -> tuple[float, float] | None:
        return pointer_fraction((event.x, event.y), self._box())

    def _report_cursor(self, text: str) -> None:
        if self._on_cursor is not None:
            self._on_cursor(text)

    def _leave(self, _event):
        self._ruler.reset()
        self._report_cursor("")
        if self._cursor_x is not None:
            self._cursor_x = None
            self._canvas.delete("plot-cursor")

    def _draw_cursor(self):
        """Update just the temporary lines. Never replot a spectrum for a mouse move."""
        canvas = self._canvas
        canvas.delete("plot-cursor")
        if self._cursor_x is None:
            return
        left, top, right, bottom = self._box()
        lo, hi = self._view[0]
        if hi <= lo or right <= left or bottom <= top:
            return
        for value, dash in ((self._ruler.start, (1, 4)), (self._cursor_x, (3, 3))):
            if value is not None and lo <= value <= hi:
                x = left + (value - lo) * (right - left) / (hi - lo)
                canvas.create_line(x, top, x, bottom, fill=self._axis_color, dash=dash, tags="plot-cursor")

    def _label_at(self, event):
        return next((hit for hit in reversed(self._label_hits)
                     if hit[0][0] <= event.x <= hit[0][2] and hit[0][1] <= event.y <= hit[0][3]), None)

    def _motion(self, event: tk.Event) -> None:
        hit = self._label_at(event)
        if hit:
            self._report_cursor(hit[2].replace("\n", " / "))
            return
        fractions = self._fractions(event)
        if self._spectrum is None or fractions is None:
            self._leave(event)
            return
        (xlo, xhi), (ylo, yhi) = self._view
        x = xlo + fractions[0] * (xhi - xlo)
        y = ylo + fractions[1] * (yhi - ylo)
        context = self._wavelength if self._appearance.bottom_axis_scale == "nm" else None
        main = self._series[0] if self._experiment and self._series else None
        measuring = event.state & 1 and main and self._layer_visible(main.layer)
        reading = self._ruler.read(main.screen() if measuring else None, (xlo, xhi), x, context)
        delta = ""
        if reading:
            x, y, delta = reading
        value = plot_axis_value(x, context)
        label = f"{value:.7g}" if value is not None else "—"
        self._report_cursor(f"x: {label} {'nm' if context else self._spectrum.x_unit}   y: {y:.7g} {self._spectrum.y_unit}   {delta}".rstrip())
        position = x if reading or self._appearance.cursor_vertical_line_visible else None
        if position is not None or self._cursor_x is not None:
            self._cursor_x = position
            self._draw_cursor()

    def detach_panel_table(self, panel_id):
        for key, (_, link, _) in tuple(self._row_links.items()):
            if link.table.panel_id == panel_id:
                del self._row_links[key]
                self._row_press = None
                self._draw_row_highlight()

    def bind_panel_table(self, table, picked):
        self.detach_panel_table(table.panel_id)
        if table.plot_points:
            for layer in self._layers:
                if layer.id == table.plot_layer_id:
                    self._row_links[layer.id] = (layer.data, PlotTableSelection(table), picked)
                    break

    def select_panel_row(self, table, index, hidden=frozenset()):
        entry = self._row_links.get(table.plot_layer_id)
        if entry and entry[1].table is table:
            entry[1].select(index, hidden)
            self._draw_row_highlight()

    def _row_projection(self):
        left, top, right, bottom = self._box()
        (xlo, xhi), (ylo, yhi) = self._view

        def project(x, y):
            return (left + (x-xlo) * (right-left) / (xhi-xlo),
                    None if y is None else bottom - (y-ylo) * (bottom-top) / (yhi-ylo))
        return project

    def _draw_row_highlight(self):
        canvas = self._canvas
        canvas.delete("plugin-row")
        if not self._row_links:
            return
        project = self._row_projection()
        left, top, right, bottom = self._box()
        for _, link, _ in self._row_links.values():
            point = link.point
            if point is None:
                continue
            x, y = project(point.x, point.y)
            if left <= x <= right:
                canvas.create_line(x, top, x, bottom, fill=ROW_HIGHLIGHT, width=2, dash=(5, 4), tags="plugin-row")
                if y is not None and top <= y <= bottom:
                    canvas.create_oval(x-5, y-5, x+5, y+5, fill=ROW_HIGHLIGHT, outline="white",
                                       width=2, tags="plugin-row")

    def _row_hit(self, x, y):
        if not self._row_links or pointer_fraction((x, y), self._box()) is None:
            return None
        project = self._row_projection()
        for key, (_, link, picked) in reversed(self._row_links.items()):
            label = next((i for i, (l, t, r, b) in self._row_label_hits.get(key, ())
                          if l <= x <= r and t <= y <= b), None)
            candidates = link.candidates(x, y, project, label)
            if candidates:
                return link, candidates, picked
        return None

    def _double_click(self, event: tk.Event) -> None:
        if (self.legends.hit(event.x, event.y) or measured_band_hit(self._band_hits, event.x, event.y)
                or self._row_hit(event.x, event.y)):
            self._start_pan(event)
        else:
            self.fit()

    def _start_pan(self, event: tk.Event) -> None:
        self._cancel_navigation()
        self._row_press = None
        self._band_pressed = None
        self._band_drag = self._band_drag_x = None
        hit = self._label_at(event)
        if hit and self.on_label_edit and not self._band_plot.preview:
            self._label_drag = hit, event.x, event.y, self._appearance
            return
        if self.legends.start(event.x, event.y):
            self._drag = None
            return
        box = self._box()
        position = event.x, event.y
        if pointer_fraction(position, box) is not None:
            left, top, right, bottom = box
            self._drag = (PanGesture(self._view, position, (right - left, bottom - top))
                          if event.state & 1 else ZoomGesture(self._view, position, box))
            target = measured_band_hit(self._band_hits, *position)
            if target is not None and self._on_band_select is not None:
                self._band_pressed = target, self._band_revision, position
                if self._on_band_edit is not None:
                    marker = next(item for item in self._band_plot.markers if item.target == target)
                    self._band_drag = PlotBandDrag(marker, self._plot_x(event.x), self._view[0])
            elif self._row_links:
                self._row_press = position

    def _end_pan(self, event: tk.Event) -> None:
        if self._label_drag:
            ((a,b,c,d), key, _, item, (px,py)), x, y, settings = self._label_drag
            self._label_drag = None
            if settings is self._appearance and self._canvas.type(item):
                dx, dy = event.x-x, event.y-y
                offset = (((a+c)/2+dx-px)/(d-b), ((b+d)/2+dy-py)/(d-b))
                if key in settings.label_offsets and abs(dx)+abs(dy) < 3:
                    offset = None
                self.on_label_edit(label_patch(settings, key, offset))
            return
        if self.legends.end(event.x, event.y):
            return
        if self._band_pressed is not None:
            target, revision, (x, y) = self._band_pressed
            self._band_pressed = None
            drag, preview = self._band_drag, self._band_drag_x
            self._band_drag = self._band_drag_x = None
            if preview is None and (event.x - x) ** 2 + (event.y - y) ** 2 <= 16:
                self._drag = None
                if measured_band_hit(self._band_hits, event.x, event.y) == target:
                    self._on_band_select(target, revision)
                return
            if drag is not None:
                self._drag = None
                self._queue_draw()
                destination = drag.position(self._plot_x(event.x))
                if destination != drag.marker.x:
                    self._on_band_edit(MOVE_PLOT_BAND, target, {"position": destination}, revision)
                return
        if self._row_press is not None:
            x, y = self._row_press
            self._row_press = None
            if (event.x-x)**2 + (event.y-y)**2 <= 16:
                hit = self._row_hit(event.x, event.y)
                if hit:
                    link, indices, picked = hit
                    index = link.pick(indices)
                    if picked(link.table, index):
                        self._draw_row_highlight()
                        self._drag = None
                        return
        if self._drag is not None:
            self._navigate(self._drag.range_at((event.x, event.y), self._navigation.full))
        self._cancel_navigation()

    def _pan(self, event: tk.Event) -> None:
        if self._label_drag:
            ((a,b,c,d), key, _, item, point), x, y, _ = self._label_drag
            self._canvas.coords(item, (a+c)/2 + event.x-x, b+1 + event.y-y)
            return
        if self.legends.move(event.x, event.y):
            return
        if self._row_press is not None:
            x, y = self._row_press
            if (event.x-x)**2 + (event.y-y)**2 <= 16:
                return
            self._row_press = None
        if self._band_pressed is not None:
            _, _, (x, y) = self._band_pressed
            if self._band_drag_x is None and (event.x - x) ** 2 + (event.y - y) ** 2 <= 16:
                return
            if self._band_drag is not None:
                self._band_drag_x = self._band_drag.position(self._plot_x(event.x))
                self._queue_draw()
                return
            self._band_pressed = None
        if isinstance(self._drag, ZoomGesture):
            self._canvas.delete("zoom-selection")
            rect = self._drag.rectangle((event.x, event.y))
            if rect:
                self._canvas.create_rectangle(*rect, outline="#2168bc", width=2, dash=(5, 2), tags="zoom-selection")
        elif self._drag is not None:
            self._navigate(self._drag.range_at((event.x, event.y), self._navigation.full))
        self._motion(event)

    def _touchpad(self, event: tk.Event) -> str | None:
        deltas = self._canvas.tk.call("tk::PreciseScrollDeltas", event.delta)
        dx, dy = map(float, self._canvas.tk.splitlist(deltas))
        return self._scroll(event, pixels=(dx, dy))

    def _horizontal_wheel(self, event: tk.Event) -> str | None:
        amount = self._wheel_delta(event)
        return self._scroll(event, angles=(amount * 8 if self._aqua else amount, 0.))

    def _scroll(self, event: tk.Event, *, pixels=(0., 0.), angles=(0., 0.)) -> str | None:
        box = self._box()
        fractions = pointer_fraction((event.x, event.y), box)
        if fractions is None:
            return None
        self._navigate(self._navigation.wheel(self._view, fractions, box[2] - box[0], pixels=pixels, angles=angles))
        self._motion(event)
        return "break"

    @staticmethod
    def _wheel_delta(event: tk.Event):
        if event.num == 4:
            return 120.
        if event.num == 5:
            return -120.
        return event.delta

    def _wheel(self, event: tk.Event) -> str | None:
        if self._aqua and event.num not in (4, 5):
            return self._scroll(event, pixels=(0., event.delta * 6))
        return self._scroll(event, angles=(0., self._wheel_delta(event)))

    def _reuse_traces(self, series, box) -> bool:
        if self._trace_cache is None or self._view == self._navigation.full:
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


    def _series_style(self, series, style):
        black = self._workspace and self._workspace.black
        if series.layer == "spectrum-trace":
            color = self._observed_color if self._series and series is self._series[0] else series.color
            return "#000000" if black else color, style.observed.width
        if series.layer == "processed-spectrum":
            return self._processed_color, style.calculated.width
        if series.layer == "background-profile":
            return self._background_color, style.background.width
        if series.layer == "reference-profile":
            color = self._ref_color if series in self._reference_profiles else series.color
            return color, style.reference.width
        return series.color, style.calculated.width

    def _layer_visible(self, layer):
        if self._axis_preview and layer == "processed-spectrum":
            return True
        field = _LAYER_VISIBILITY.get(layer)
        return field is None or getattr(self._appearance, field)

    def _draw_marker(self, canvas, x, y, color, layer, *, size=None, outline=""):
        radius = (self._appearance.marker_size if size is None else size) / 2
        options = {"fill": color, "outline": outline, "tags": (layer,)}
        shape = self._appearance.marker_shape
        if shape == "Circle":
            canvas.create_oval(x-radius, y-radius, x+radius, y+radius, **options)
        elif shape == "Square":
            canvas.create_rectangle(x-radius, y-radius, x+radius, y+radius, **options)
        elif shape == "Triangle":
            canvas.create_polygon(x, y-radius, x+radius, y+radius, x-radius, y+radius, **options)
        else:
            canvas.create_polygon(x, y-radius, x+radius, y, x, y+radius, x-radius, y, **options)

    def _draw_axes(self, canvas, box, sx, sy, x_ticks, y_ticks):
        left, top, right, bottom = box
        settings = self._appearance
        color = self._axis_color
        tick_font = ("TkDefaultFont", settings.tick_font_size)
        label_font = ("TkDefaultFont", settings.label_font_size)
        x_label = tr("Raman shift" if self._kind == "raman" else "Wavenumber")
        relative = bool(self._workspace and self._workspace.normalized) or (
            self._spectrum is None and (self._reference_profiles or self._layers))
        y_label = tr("Relative intensity" if relative else "Intensity")
        if canvas is not self._canvas:
            from vibrational_finder.plot_export.preferences import export_caption, label_language
            language = label_language()
            if language != "plot":
                x_label = "Raman shift" if self._kind == "raman" else "Wavenumber"
                y_label = "Relative intensity" if relative else "Intensity"
        x_unit = self._spectrum.x_unit if self._spectrum else "cm⁻¹"
        y_unit = "" if relative else self._spectrum.y_unit if self._spectrum else "a.u."
        for side, fixed, direction, horizontal in (
            ("bottom", bottom, 1, True), ("top", top, -1, True),
            ("left", left, -1, False), ("right", right, 1, False),
        ):
            if not getattr(settings, f"{side}_axis_visible"):
                continue
            axis = plot_axis_label(settings, side, x_label=x_label, y_label=y_label, y_unit=y_unit,
                                   x_unit=x_unit, wavelength_context=self._wavelength)
            values_visible = getattr(settings, f"{side}_axis_values_visible")
            endpoints = (left, fixed, right, fixed) if horizontal else (fixed, top, fixed, bottom)
            canvas.create_line(*endpoints, fill=color, width=settings.axis_width)
            ticks = x_ticks if horizontal else y_ticks
            major_values = [value for value, major in ticks if major]
            step = major_values[1] - major_values[0] if len(major_values) > 1 else 0.
            strings = (wavelength_tick_labels(major_values, step, axis.wavelength_context)
                       if axis.wavelength_context is not None else [f"{value:.6g}" for value in major_values])
            labels = dict(zip(major_values, strings))
            for value, major in ticks:
                pixel = sx(value) if horizontal else sy(value)
                length = settings.tick_length if major else settings.tick_length * .55
                end = fixed + direction * length
                if length:
                    coords = (pixel, fixed, pixel, end) if horizontal else (fixed, pixel, end, pixel)
                    canvas.create_line(*coords, fill=color, width=settings.axis_width)
                if not (values_visible and labels.get(value)):
                    continue
                text = labels[value]
                if horizontal:
                    canvas.create_text(pixel, end + direction * 3, anchor="n" if direction > 0 else "s",
                                       text=text, fill=color, font=tick_font)
                else:
                    canvas.create_text(end + direction * 3, pixel, anchor="w" if direction > 0 else "e",
                                       text=text, fill=color, font=tick_font)
            if getattr(settings, f"{side}_axis_label_visible"):
                name = axis.text
                if canvas is not self._canvas and not getattr(settings, f"{side}_axis_label"):
                    name = export_caption(name, language)
                text = f"{name} ({axis.units})" if axis.units else name
                offset = settings.tick_length + (settings.tick_font_size * (2 if horizontal else 4)
                                                if values_visible else 0) + settings.label_font_size * .75 + 4
                center = fixed + direction * offset
                if horizontal:
                    canvas.create_text((left + right) / 2, center, text=text, fill=color, font=label_font)
                else:
                    canvas.create_text(center, (top + bottom) / 2, text=text, fill=color, font=label_font, angle=90)

    def _draw(self, capture=None) -> None:
        exporting = capture is not None
        canvas = capture if exporting else self._canvas
        box = self._box()
        left, top, right, bottom = box
        settings = self._appearance
        style = self._style
        series_to_draw = self._shown_series()
        reuse = not exporting and self._reuse_traces(series_to_draw, box)
        if not exporting and not reuse:
            canvas.delete("all")
            self._trace_cache = None
        if right <= left + 10 or bottom <= top + 10:
            if not exporting:
                self.legends.clear_hitboxes()
                self._band_hits = ()
            return
        (xlo, xhi), (ylo, yhi) = self._view
        width, height = right - left, bottom - top

        def sx(value: float) -> float:
            return left + (value - xlo) / (xhi - xlo) * width

        def sy(value: float) -> float:
            return bottom - (value - ylo) / (yhi - ylo) * height

        x_ticks = tuple(plot_tick_levels(settings, "bottom", xlo, xhi, width))
        y_ticks = tuple(plot_tick_levels(settings, "left", ylo, yhi, height))
        if settings.grid_visible:
            for x, _ in x_ticks:
                canvas.create_line(sx(x), top, sx(x), bottom, fill=self._grid_color, width=settings.grid_width, tags=("grid",))
            for y, _ in y_ticks:
                canvas.create_line(left, sy(y), right, sy(y), fill=self._grid_color, width=settings.grid_width, tags=("grid",))
        if self._reference_lines_visible():
            for position, color in zip(self.reference_lines, self._reference_colors):
                if xlo <= position <= xhi:
                    px = max(left + 2, min(right - 1, sx(position)))
                    canvas.create_line(px, top, px, bottom, fill=self._ref_color if color == _OVERLAY else color,
                                       tags=("reference",))
        if reuse:
            canvas.tag_raise("motion-trace")
        else:
            window = MotionWindow(xlo, xhi, width)
            if not exporting and self._view != self._navigation.full:
                window = MotionWindow.around(xlo, xhi, width)
                self._trace_cache = window, self._view, box, series_to_draw
            for series in series_to_draw:
                points = series.visible_points(window.left, window.right, window.pixels, full=exporting)
                coords = [p for x, y in points for p in (sx(x), sy(y))]
                tag = series.layer
                color, weight = self._series_style(series, style)
                if len(coords) >= 4:
                    # Share one endpoint across chunks to keep thick Win32 paths responsive.
                    split = not exporting and self._win32 and not series.dashed
                    step = 2 * 128 if split else len(coords)
                    for start in range(0, len(coords) - 2, step):
                        canvas.create_line(*coords[start:start + step + 2], fill=color, width=weight,
                                           capstyle=tk.ROUND if split else tk.BUTT,
                                           joinstyle=tk.BEVEL if split else tk.ROUND,
                                           tags=(tag, "motion-trace"), dash=(6, 3) if series.dashed else ())
                elif len(coords) == 2:
                    if not exporting:
                        self._trace_cache = None
                    x, y = coords
                    canvas.create_oval(x - 2, y - 2, x + 2, y + 2, fill=color, outline="", tags=(tag,))
        for mark in self._marks:
            if not self._layer_visible(mark.layer):
                continue
            if not xlo <= mark.x <= xhi or (mark.y is not None and not ylo <= mark.y <= yhi):
                continue
            x = sx(mark.x)
            y = sy(mark.y) if mark.y is not None else top + 6
            if mark.y is None:
                canvas.create_line(x, top, x, bottom, fill=mark.color, dash=(3, 3), tags=(mark.layer,))
            elif not mark.label_only:
                self._draw_marker(canvas, x, y, mark.color, mark.layer)
            if mark.label and (mark.layer != "spectrum-mark" or settings.layer_peak_labels_visible):
                upward = mark.label_only or mark.layer == "spectrum-mark"
                centered = mark.label_only and mark.layer == "plugin-mark"
                canvas.create_text(x if centered else x + 5, y - 2 if upward else y + 1,
                                   anchor="s" if centered else "sw" if upward else "nw",
                                   text=mark.label, fill=mark.color, font=("TkDefaultFont", 9), tags=("peak-label",))

        if not exporting and self._row_links:
            self._draw_row_highlight()
        hits = []
        band_preview = self._band_plot.preview
        fill, outline = (BAND_PREVIEW_FILL, BAND_PREVIEW_LINE) if band_preview else (BAND_FILL, BAND_LINE)
        show_bands = not (exporting and band_preview)
        for marker in self._band_plot.markers if show_bands else ():
            if xlo <= marker.x <= xhi and ylo <= marker.y <= yhi:
                x, y = sx(marker.x), sy(marker.y)
                size = measured_band_size(settings.marker_size, marker.selected)
                self._draw_marker(canvas, x, y, fill, "spectrum-mark", size=size, outline=outline)
                if not band_preview:
                    hits.append((marker.target, x, y, size))
        if not exporting:
            self._band_hits = tuple(hits)
            if self._band_drag_x is not None:
                x = sx(self._band_drag_x)
                canvas.create_line(x, top, x, bottom, fill=BAND_LINE, dash=(4, 3))

        if not exporting and (settings.cursor_vertical_line_visible or self._ruler.anchor is not None):
            self._draw_cursor()
        full_width, full_height = self._canvas.winfo_width(), self._canvas.winfo_height()
        for rect in ((0, 0, full_width, top), (0, top, left, bottom),
                     (right, top, full_width, bottom), (0, bottom, full_width, full_height)):
            canvas.create_rectangle(*rect, fill=self._paper, outline="")
        if settings.plot_border_visible and settings.plot_border_width:
            canvas.create_rectangle(left, top, right, bottom, outline=self._border_color, width=settings.plot_border_width)
        self._draw_axes(canvas, box, sx, sy, x_ticks, y_ticks)
        if settings.title_visible:
            title = settings.title_text or (tr(_DEFAULT_TITLE) if self._title == _DEFAULT_TITLE else self._title)
            canvas.create_text((left + right) / 2, 5, anchor="n", text=title, fill=self._title_color,
                               font=("TkDefaultFont", settings.title_font_size))
        occupied = self.legends.draw(canvas, LegendViewport(box, self._view), settings.legend_font_size,
                                     self._paper, self._legend_color, live=not exporting,
                                     traces_visible=settings.layer_observed_visible)
        self._draw_band_labels(canvas, (left + 2, top + 2, right - 2, bottom - 2), sx, sy, occupied,
                               show_bands=show_bands, live=not exporting)
        if not exporting:
            self._row_label_hits.clear()
        for key, index, label, y in self._mode_labels:
            text = plot_label_text(label, settings)
            if not text:
                continue
            lines = text.split("\n")
            size = max(map(self._band_font.measure, lines)) + 4, self._band_font.metrics("linespace")*len(lines)+4
            x = sx(label.x)
            placed = place_mode_label((x, sy(y)), size, box, occupied)
            if placed:
                rect, _ = placed
                canvas.create_text((rect[0]+rect[2])/2, rect[1]+1, anchor="n", justify="center",
                                   text=text, fill=_color(label.color),
                                   font=self._band_font, tags=("peak-label",))
                if not exporting:
                    self._row_label_hits.setdefault(key, []).append((index, rect))
        if (self._spectrum is None and not self.reference_lines and not self._reference_profiles
                and not self._series and not self._marks):
            canvas.create_text((left + right) / 2, (top + bottom) / 2, text=tr("No spectrum selected"), fill=self._axis_color)

    def _draw_band_labels(self, canvas, bounds, sx, sy, occupied, *, show_bands, live):
        measured = self._band_plot.labels if show_bands else ()
        annotations = (*measured, *(label for label, layer in self._annotations if self._layer_visible(layer)))
        if live:
            self._label_hits.clear()
        if not annotations:
            return
        height = self._band_font.metrics("linespace") + 2

        def measure(_, text):
            if text not in self._band_label_widths:
                self._band_label_widths[text] = self._band_font.measure(text) + 2
            return self._band_label_widths[text], height

        entries = ((l, l, sx(l.x), sy(l.y)) for l in annotations)
        for label, key, text, details, rect, point in layout_labels(entries, self._appearance, bounds, occupied, measure):
            item = canvas.create_text((rect[0]+rect[2])/2, rect[1]+1, anchor="n", text=text,
                                      fill=_color(label.color), font=self._band_font, tags=("peak-label",))
            if live:
                self._label_hits.append((rect, key, details, item, point))
