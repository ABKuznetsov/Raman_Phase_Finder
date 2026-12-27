"""Tk Canvas rendering and mouse gestures for shared plot legends."""

from dataclasses import dataclass, replace
from tkinter import font as tkfont

from vibrational_finder.interface_model.language import tr
from vibrational_finder.plot_legends import LegendTrace, LegendViewport, legend_box
from vibrational_finder.plugin_api.plot_legends import PlotLegend


_TAGS = ("legend",)


@dataclass(frozen=True, slots=True)
class _Drag:
    legend: PlotLegend
    revision: int
    viewport: LegendViewport
    offset: tuple[float, float]
    start: tuple[int, int]

    def at(self, x, y):
        return self.viewport.data(x + self.offset[0], y + self.offset[1])


class CanvasLegends:
    def __init__(self, canvas, redraw, moved):
        self.canvas = canvas
        self.redraw = redraw
        self.moved = moved
        self.legends = ()
        self.revision = 0
        self.traces = {}
        self._boxes = {}
        self._viewport = None
        self._drag = None
        self._pointer = None
        self._fonts = {}

    def set_models(self, legends, revision):
        self.revision = revision
        if legends != self.legends:
            self.legends = legends
            self._drag = None
            self._boxes.clear()
            self.redraw()

    def set_traces(self, series):
        self.traces.clear()
        for owner, trace in series.items():
            if trace.ascends:
                grid, intensity = trace.x, trace.y
            else:
                grid, intensity = zip(*sorted(zip(trace.x, trace.y), key=lambda point: point[0]))
            self.traces[owner] = LegendTrace(grid, intensity, trace.y_extent[0])

    def _hit(self, x, y):
        for target, rect in reversed(tuple(self._boxes.items())):
            left, top, right, bottom = rect
            if left <= x <= right and top <= y <= bottom:
                return target, rect
        return None

    def hit(self, x, y):
        return self._hit(x, y) is not None

    def clear_hitboxes(self):
        self._boxes.clear()

    def start(self, x, y):
        found = self._hit(x, y)
        if found is None or self.moved is None:
            return False
        target, (left, top, right, bottom) = found
        legend = next(legend for legend in self.legends if legend.target == target)
        ax, ay = legend.anchor
        self._drag = _Drag(legend, self.revision, self._viewport,
                           (left + ax * (right - left) - x, top + ay * (bottom - top) - y), (x, y))
        self._pointer = (x, y)
        return True

    def move(self, x, y):
        if self._drag is None:
            return False
        self._pointer = (x, y)
        self.redraw()
        return True

    def end(self, x, y):
        drag, self._drag = self._drag, None
        if drag is None:
            return False
        if (x, y) != drag.start:
            self.moved(drag.legend.target, *drag.at(x, y), drag.revision)
        self.redraw()
        return True

    def _measure(self, font, max_width, legend, color):
        normal, bold = font, (*font, "bold")
        for style in (normal, bold):
            if style not in self._fonts:
                self._fonts[style] = tkfont.Font(root=self.canvas, font=style)
        line_height = self._fonts[normal].metrics("linespace") + 2
        rows = []
        if legend.title:
            rows.append((("text", legend.title, legend.color, bold),
                         *(("text", "●", pen, normal) for pen, _ in legend.symbols)))
        for phase in legend.phases:
            parts = tuple(("text" if sample.text else sample.kind, sample.text, phase.color, normal)
                          for sample in phase.samples)
            rows.append((*parts, ("text", tr(phase.name), color if parts else phase.color, normal)))
        measured = []
        for row in rows:
            pieces = []
            used = 0
            for kind, text, pen, style in row:
                native = self._fonts[style]
                if text:
                    if native.measure(text) + 5 > max_width:
                        while text and native.measure(text + "…") + 5 > max_width:
                            text = text[:-1]
                        text += "…"
                    width = native.measure(text) + 5
                else:
                    width = 12 if kind in {"marker", "tick"} else 22
                if pieces and used + width > max_width:
                    measured.append((used, tuple(pieces)))
                    used, pieces = 0, []
                used += width
                pieces.append((kind, text, pen, style, width))
            if pieces:
                measured.append((used, tuple(pieces)))
        if not legend.title:
            packed = []
            for used, pieces in measured:
                if packed and packed[-1][0] + used <= max_width:
                    previous, row = packed.pop()
                    packed.append((previous + used, row + pieces))
                else:
                    packed.append((used, pieces))
            measured = packed
        width = max((used for used, _ in measured), default=0) + 10
        return (width, len(measured) * line_height + 6), line_height, tuple(pieces for _, pieces in measured)

    def draw(self, output, viewport, font_size, paper_color, text_color, *, live, traces_visible):
        if live:
            self._boxes.clear()
            self._viewport = viewport
        if not self.legends:
            return []
        font = ("TkDefaultFont", min(32, max(6, font_size)))
        width = viewport.box[2] - viewport.box[0]
        height = viewport.box[3] - viewport.box[1]
        occupied = []
        traces = tuple(self.traces.values()) if traces_visible else ()
        legends = sorted(self.legends, key=lambda legend: (legend.spectrum_id is not None, legend.position is None))
        for legend in legends:
            if live and self._drag is not None and legend.target == self._drag.legend.target:
                legend = replace(legend, position=self._drag.at(*self._pointer))
            size, line_height, rows = self._measure(font, max(10, width * .78 - 10), legend, text_color)
            if size[1] > height - 10:
                available = max(1, int((height - 16) // line_height))
                rows = (*rows[:available - 1], (("text", "…", text_color, font, 10),))
                size = size[0], len(rows) * line_height + 6
            trace = self.traces.get(legend.spectrum_id) if traces_visible else None
            rect = legend_box(viewport, legend, size, occupied, traces, trace.baseline if trace else None)
            if rect is None:
                continue
            occupied.append(rect)
            self._paint(output, rect, rows, line_height, paper_color, legend.color)
            if live:
                self._boxes[legend.target] = rect
        return occupied

    @staticmethod
    def _paint(canvas, rect, rows, line_height, paper_color, border_color):
        left, top, _right, _bottom = rect
        canvas.create_rectangle(*rect, outline=border_color, fill=paper_color, tags=_TAGS)
        for row, pieces in enumerate(rows):
            x = left + 5
            y = top + 3 + line_height * (row + .5)
            for kind, text, color, font, width in pieces:
                if text:
                    canvas.create_text(x, y, text=text, fill=color, font=font, anchor="w", tags=_TAGS)
                elif kind == "marker":
                    canvas.create_oval(x + 2, y - 3, x + 8, y + 3, outline=color, fill=color, tags=_TAGS)
                elif kind == "tick":
                    canvas.create_line(x + 5, y - 4, x + 5, y + 4, fill=color, tags=_TAGS)
                else:
                    dash = (4, 3) if kind == "dash" else (1, 2) if kind == "dot" else ()
                    canvas.create_line(x + 1, y, x + width - 5, y, fill=color, width=1.3, dash=dash, tags=_TAGS)
                x += width
