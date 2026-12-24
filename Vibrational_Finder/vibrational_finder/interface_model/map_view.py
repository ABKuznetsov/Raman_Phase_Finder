"""Shared drawing geometry for the two native 2D map canvases."""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from pathlib import Path

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.interface_model.language import tr
from vibrational_finder.interface_model.map_screen import MAP_SCREEN, adapt_maps
from vibrational_finder.services.project_maps import _unpack, inspect_map

BACKGROUND = "#111921"
INK = "#deeaf0"
GRID = "#2c3b48"
ACCENT = "#ffca62"
_RAMP = [(32, 18, 75), (53, 63, 144), (33, 129, 158), (26, 176, 138), (140, 211, 85), (255, 235, 82)]


def _color(index):
    i = min(4, index // 51)
    t = (index - i * 51) / 51
    return bytes(round(a * (1 - t) + b * t) for a, b in zip(_RAMP[i], _RAMP[i+1]))


_COLORS = tuple(map(_color, range(256)))


class Heatmap:
    def __init__(self, raw, shape, pitch):
        self.rows, self.columns, _ = shape
        dx, dy = pitch or (1, 1)
        self.aspect = (self.columns / self.rows) * (dx / dy)
        if not isfinite(self.aspect) or self.aspect <= 0:
            raise ValueError("Invalid spatial calibration.")
        values = _unpack(raw, "d")
        self.low, self.high = min(values), max(values)
        span = self.high - self.low
        if not isfinite(span):
            raise ValueError("Raman map contains non-finite intensities.")
        indices = bytearray()
        for start in range(0, len(values), 8192):
            checkpoint()
            if span:
                indices.extend(round((v - self.low) / span * 255) for v in values[start:start+8192])
            else:
                indices.extend(bytes([128]) * min(8192, len(values)-start))
        self._indices = bytes(indices)
        self._cache = None

    def raster(self, width, height):
        """Nearest cell sampling keeps measured pixel boundaries visible."""
        if self._cache and self._cache[:2] == (width, height):
            return self._cache[2]
        columns = [int((x + .5) * self.columns / width) for x in range(width)]
        rows = []
        prev = None
        for y in range(height):
            offset = int((y + .5) * self.rows / height) * self.columns
            if prev != offset:
                row = b"".join(_COLORS[self._indices[offset + col]] for col in columns)
                prev = offset
            rows.append(row)
        self._cache = width, height, b"".join(rows)
        return self._cache[2]


@dataclass(frozen=True)
class MapRect:
    x: int
    y: int
    w: int
    h: int
    columns: int
    rows: int

    def cell(self, x, y, clamp=False):
        if not clamp and not (self.x <= x < self.x + self.w and self.y <= y < self.y + self.h):
            return None
        return (max(0, min(self.columns - 1, (2*(x - self.x)+1) * self.columns // (2*self.w))),
                max(0, min(self.rows - 1, (2*(y - self.y)+1) * self.rows // (2*self.h))))

    def outline(self, box):
        x, y, right, bottom = box
        return (self.x + x*self.w/self.columns, self.y + y*self.h/self.rows,
                self.x + right*self.w/self.columns, self.y + bottom*self.h/self.rows)


def drag_box(start, end):
    return min(start[0], end[0]), min(start[1], end[1]), max(start[0], end[0])+1, max(start[1], end[1])+1


CALIBRATION_HINT = "Optional X and Y steps. Leave both empty for pixel coordinates."
COORDINATES = "Enter X Y for one pixel or X₁ Y₁ X₂ Y₂ for a rectangle."


def dimensions(shape):
    rows, cols, channels = shape
    return f"{cols} × {rows} px   ·   {channels} {tr('channels')}"


def axis_selection(current, browse):
    path = None if current else browse() or None
    return path, f"×   {Path(path).name}" if path else tr("Load shift axis from text…")


def coordinate_prompt(frame):
    rows, cols, _ = frame.layer.data.shape
    x, y, right, bottom = frame.layer.box
    text = f"{x} {y}" if (right-x, bottom-y) == (1, 1) else f"{x} {y} {right-1} {bottom-1}"
    return tr(COORDINATES) + f"\nX   0–{cols-1}     Y   0–{rows-1}    ·    " + tr("Both endpoints included."), text


class MapInteraction:
    """Shared dialog controller. Renderers supply widgets and native prompts only."""
    def __init__(self, editor, renderer, capabilities):
        self.spec = adapt_maps(MAP_SCREEN, capabilities)
        self._sent = {}
        self._frame = None
        self.editor, self.renderer = editor, renderer
        self.area = self.start = self.box = None
        self._controls = {item.id: item for row in self.spec.rows for item in row}
        self._actions = {
            "load": self._import,
            "maps": lambda: self.request(editor.open, renderer.value("maps")),
            "remove": lambda: self.request(editor.remove),
            "band": lambda: self.request(editor.band, renderer.value("low"), renderer.value("high")),
            "whole": lambda: self.request(editor.whole),
            "origin": self._origin,
            "coordinates": self._coordinates,
            "stop": lambda: self.request(editor.stop),
            "cancel": lambda: renderer.finish(None),
            "keep": lambda: self._keep(False),
            "add": lambda: self._keep(True),
        }

    def mount(self):
        for row in self.spec.rows:
            self.renderer.add_row(row, self.invoke)
        self.refresh()

    def _enabled(self, item):
        return {"ready": self.editor.preview is not None and not self.editor.busy,
                "idle": not self.editor.busy, "busy": self.editor.busy, "always": True}[item.when]

    def invoke(self, control_id):
        control = self._controls.get(control_id)
        if control is None or control.kind not in {"button", "entry", "choice"}:
            raise ValueError("Unknown map control.")
        action = control.submit or control.id
        if self._enabled(control) and self._enabled(self._controls[action]):
            self._actions[action]()

    def refresh(self):
        editor, frame = self.editor, self.editor.preview
        low, high = frame.layer.band if frame else ("", "")
        values = {"maps": (editor.names, editor.index), "low": str(low), "high": str(high),
                  "info": frame.description if frame else "", "selection": frame.selection if frame else ""}
        if frame and "summary" in self._controls:
            i = max(range(len(frame.spectrum)), key=frame.spectrum.__getitem__)
            values["summary"] = f"{frame.layer.data.axis[i]:.6g} cm⁻¹   ·   I max {frame.spectrum[i]:.6g}"
        for item in self._controls.values():
            if item.kind != "status":
                self._display(item, self._enabled(item), values.get(item.id))
        self._frame = frame

    def _display(self, item, enabled, value):
        state = (enabled, value)
        if self._sent.get(item.id) == state and (item.kind != "canvas" or self._frame is self.editor.preview):
            return
        self.renderer.display(item, enabled, value)
        self._sent[item.id] = state

    def status(self, message):
        self._display(self._controls["status"], True, message)

    def draw(self, canvas, width, height):
        frame = self.editor.preview
        if getattr(self, "_line_frame", None) is not frame or self._line_width != width:
            self._line_frame, self._line_width, self._line = frame, width, None

        def line(axis, values, pixels):
            if self._line is None:
                self._line = plot_line(axis, values, pixels)
            return self._line
        self.area = draw(canvas, width, height, frame, self.box, line=line)

    def _origin(self):
        frame = self.editor.preview
        peak = max(range(len(frame.spectrum)), key=frame.spectrum.__getitem__)
        text = self.renderer.prompt(tr("Value origin"), tr("Channel index (from 0)"), str(peak))
        if text is not None:
            try:
                channel = int(text)
            except ValueError:
                self.status(tr("Invalid channel index."))
                return
            self.request(self.editor.origin, channel)

    def _coordinates(self):
        prompt, text = coordinate_prompt(self.editor.preview)
        value = self.renderer.prompt(tr(self._controls["coordinates"].label), prompt, text)
        if value is not None:
            self.request(self.editor.select_coordinates, value)

    def _import(self):
        path = self.renderer.choose_file(tr(self._controls["load"].label))
        if not path:
            return
        try:
            shape, _ = inspect_map(path)
            settings = self.renderer.calibrate(shape)
        except Exception as exc:
            self.status(tr(str(exc)))
            return
        if settings is not None:
            self.request(self.editor.import_file, path, shape, *settings)

    def _keep(self, add):
        try:
            self.editor.accept(add)
        except Exception as exc:
            self.status(tr(str(exc)))
            return
        self.renderer.finish(add)

    def request(self, operation, *args):
        try:
            operation(*args)
        except Exception as exc:
            self.status(tr(str(exc)))
            return
        self.refresh()
        self.status(self.editor.progress)

    def tick(self):
        if self.editor.busy:
            try:
                self.editor.poll()
            except Exception as exc:
                self.refresh()
                self.status(tr(str(exc)) or type(exc).__name__)
                return
            if not self.editor.busy:
                self.refresh()
            self.status(self.editor.progress or getattr(self.editor.preview, "origin", ""))

    def press(self, x, y):
        if self.area:
            self.start = self.area.cell(x, y)
            self.box = drag_box(self.start, self.start) if self.start else None

    def move(self, x, y):
        if self.area and self.start:
            self.box = drag_box(self.start, self.area.cell(x, y, True))

    def release(self, x, y):
        self.move(x, y)
        if self.box:
            box = self.box
            self.box = self.start = None
            self.request(self.editor.select, box)


def plot_line(axis, values, width):
    """Use the same Core projection and M4 extrema as the spectrum canvas."""
    from vibrational_finder.core.plot_runtime import ScreenSeries

    if len(axis) == 1:
        return [(.5, .5)]
    if axis[0] > axis[-1]:
        axis, values = axis[::-1], values[::-1]
    trace = ScreenSeries(axis, values)
    from scientific_core.plot import PlotViewport, PlotWorkspace

    view = PlotViewport(float(axis[0]), float(axis[-1]), int(width), 1)
    workspace = PlotWorkspace(trace.series, view)
    try:
        path = workspace.plan().repaint.frame.paths["y"]
        return [(x / width, y) for x, y in path]
    finally:
        workspace.close()


def draw(canvas, width, height, frame, box=None, *, line=plot_line):
    """Canvas adapters use the same positions, orientation, labels and hit testing."""
    if width < 360 or height < 180 or frame is None:
        canvas.text(width/2, height/2, tr("Import a Raman map to begin."))
        return None
    image = frame.heatmap
    mid = int(width * .48)
    room = mid - 42
    w = max(1, min(room, round(min(room, (height - 110) * image.aspect))))
    h = max(1, round(min(height - 110, w / image.aspect)))
    area = MapRect((mid-w)//2, 36 + (height-110-h)//2, w, h, image.columns, image.rows)
    canvas.text(mid/2, 17, tr("Mean band intensity"))
    canvas.image(area.x, area.y, w, h, image.raster(w, h))
    left, top, right, bottom = area.outline(box or frame.layer.box)
    for color, stroke in (("#101119", 4), ("#ffffff", 2)):
        canvas.box(left, top, max(left+2, right), max(top+2, bottom), color, stroke)
    canvas.text(mid/2, height-60, "X →     Y ↓     ·     " + tr("origin at top left"))
    bar = max(1, mid-52)
    colors = b"".join(_COLORS[round(i * 255 / max(1, bar-1)) if image.low != image.high else 128]
                      for i in range(bar))
    canvas.image(26, height-42, bar, 9, colors * 9)
    canvas.text(26, height-16, f"{image.low:.5g}", "left")
    canvas.text(mid-26, height-16, f"{image.high:.5g}", "right")

    canvas.line([(mid, 10), (mid, height-10)], GRID, 1)
    x0, x1, y0, y1 = mid + 78, width-30, 48, height-63
    axis, values = frame.layer.data.axis, frame.spectrum
    xmin, xmax, ymin, ymax = min(axis), max(axis), min(values), max(values)
    if ymax == ymin:
        padding = max(abs(ymin)*.05, 1.)
        ymin, ymax = ymin-padding, ymax+padding
    canvas.text((mid+width)/2, 17, tr("Selected spectrum") + "   ·   I (a.u.)")
    if xmin < xmax:
        low, high = frame.layer.band
        start = x0+(max(xmin, low)-xmin)/(xmax-xmin)*(x1-x0)
        end = x0+(min(xmax, high)-xmin)/(xmax-xmin)*(x1-x0)
        canvas.box(start, y0, max(start+1, end), y1, "#203d45", 0)
    for i in range(5):
        x, y = x0 + i*(x1-x0)/4, y0 + i*(y1-y0)/4
        canvas.line([(x, y0), (x, y1)], GRID, 1)
        canvas.line([(x0, y), (x1, y)], GRID, 1)
        canvas.text(x0-8, y, f"{ymax-i*(ymax-ymin)/4:.4g}", "right")
        if xmin != xmax or i == 2:
            canvas.text(x, y1+16, f"{xmin+i*(xmax-xmin)/4:.5g}")
    canvas.text((x0+x1)/2, height-18, tr("Raman shift (cm⁻¹)"))
    points = [(x0+u*(x1-x0), y0+v*(y1-y0)) for u, v in line(axis, values, max(1, x1-x0))]
    if len(points) == 1:
        x, y = points[0]
        canvas.box(x-3, y-3, x+3, y+3, ACCENT, 0)
    else:
        canvas.line(points, ACCENT, 1.6)
    return area
