"""Shared drawing geometry for the native map and volume canvases."""
from __future__ import annotations

from dataclasses import dataclass, replace
from math import isfinite
import re
from pathlib import Path

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.interface_model.language import tr
from vibrational_finder.interface_model.map_screen import MAP_SCREEN, adapt_maps
from vibrational_finder.services.project_maps import _unpack, inspect_map

BACKGROUND = "#ffffff"
INK = "#17191d"
GRID = "#dfe3e8"
ACCENT = "#c40046"
_RAMP = [(32, 18, 75), (53, 63, 144), (33, 129, 158), (26, 176, 138), (140, 211, 85), (255, 235, 82)]


def _color(index):
    i = min(4, index // 51)
    t = (index - i * 51) / 51
    return bytes(round(a * (1 - t) + b * t) for a, b in zip(_RAMP[i], _RAMP[i+1]))


_COLORS = tuple(map(_color, range(256)))


class Heatmap:
    def __init__(self, raw, shape, pitch, spans=()):
        self.rows, self.columns, _ = shape
        dx, dy = pitch or (1, 1)
        self.aspect = (self.columns / self.rows) * (dx / dy)
        if not isfinite(self.aspect) or self.aspect <= 0:
            raise ValueError("Invalid spatial calibration.")
        values = _unpack(raw, "d")
        self.rgb = self.field = None
        self.recipe = ()
        self.spans = spans
        if spans:
            def valid():
                return (values[y*self.columns+x] for y, (a, b) in enumerate(spans) for x in range(a, b))
            self.low, self.high = min(valid()), max(valid())
        else:
            self.low, self.high = min(values), max(values)
        span = self.high - self.low
        if not isfinite(span):
            raise ValueError("Raman map contains non-finite intensities.")
        indices = bytearray()
        for start in range(0, len(values), 8192):
            checkpoint()
            if span:
                indices.extend(min(255, max(0, round((v - self.low) / span * 255))) for v in values[start:start+8192])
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
                a, b = self.spans[offset//self.columns] if self.spans else (0, self.columns)
                if self.field:
                    row = b"".join(self.rgb[3*(offset+col):3*(offset+col+1)] if a<=col<b else b"\xff"*3
                                   for col in columns)
                else:
                    row = b"".join((self.rgb[offset+col] if self.rgb else _COLORS[self._indices[offset+col]])
                                   if a<=col<b else b"\xff"*3 for col in columns)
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


def calibration_fields(fields, shape):
    return fields + (("Z step (µm)", ""),) if len(shape) == 4 else fields


def dimensions(shape):
    rows, cols, channels = shape[-3:]
    prefix = f"Z × {shape[0]}   ·   " if len(shape) == 4 else ""
    return prefix + f"{cols} × {rows} px   ·   {channels} {tr('channels')}"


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
        if editor.embedded and hasattr(renderer, "series_controls"):
            # Project navigation belongs to the tree. The wheel moves the section.
            self.spec = replace(self.spec, rows=tuple(
                tuple(c for c in row if c.id not in {"maps", "depth"}) for row in self.spec.rows))
        self._sent = {}
        self.scene = self.pending_copy = None
        self._frame = None
        self._line_frame = self._line_width = self._line = None
        self.editor, self.renderer = editor, renderer
        self.trace = self.drag_band = None
        self.area = self.start = self.box = None
        self._controls = {item.id: item for row in self.spec.rows for item in row}
        self._actions = {
            "load": self._import,
            "maps": lambda: self.request(editor.open, renderer.value("maps")),
            "depth": lambda: self.request(editor.select_plane, renderer.value("depth")),
            "plane": lambda: self.volume_action(self.scene.toggle_plane),
            "volume": self.toggle_volume,
            "remove": lambda: self.request(editor.remove),
            "band": self._band,
            "whole": self.whole,
            "origin": self._origin,
            "coordinates": self._coordinates,
            "stop": lambda: self.request(editor.stop),
            "cancel": lambda: renderer.finish(None),
            "keep": lambda: self._keep(False),
            "add": lambda: self._keep(True),
        }

    def mount(self):
        rows = self.spec.rows
        if self.editor.embedded and hasattr(self.renderer, "series_controls"):
            ids = ("load","plane","volume","whole","keep","stop")
            rows = (tuple(self._controls[k] for k in ids), rows[1], rows[2],
                    tuple(c for row in rows for c in row if c.id not in ids and
                          c not in rows[1] and c not in rows[2]))
        for row in rows:
            self.renderer.add_row(row, self.invoke)
        self.refresh()

    def _enabled(self, item):
        if item.id == "plane" and (not self.scene or self.scene.slice_view):
            return False
        if item.id in ("depth", "volume") and not (self.editor.preview and self.editor.preview.layer.data.depths):
            return False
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
        data = frame.layer.data if frame else None
        values["depth"] = (([f"Z {z:g} µm" for z in data.depths], data.plane)
                           if data and data.depths else (["2D"], 0))
        from vibrational_finder.interface_model.learning import demo_mode
        if demo_mode() and data and data.name in ("THP-1 002", "THP-1 003"):
            values["hint"] = "Kallepitis et al. (2017) · CC BY 4.0 · doi:10.5281/zenodo.256329"
        else:
            values["hint"] = tr("Click a pixel or drag a rectangle to preview its mean spectrum.")
        if frame and not demo_mode():
            values["hint"] = tr("Click or drag on the map for a spectrum, on the spectrum for a line or band.")
        if self.scene:
            values["hint"] = scene_hint(self.scene)
        if frame and "summary" in self._controls:
            i = max(range(len(frame.spectrum)), key=frame.spectrum.__getitem__)
            values["summary"] = f"{frame.layer.data.axis[i]:.6g} cm⁻¹   ·   I max {frame.spectrum[i]:.6g}"
        for item in self._controls.values():
            if item.kind != "status":
                self._display(item, self._enabled(item), values.get(item.id))
        self._frame = frame
        if hasattr(self.renderer, "series_controls"):
            self.renderer.series_controls(frame, self.scene, not editor.busy)

    def can_copy_map(self):
        frame = self.editor.preview
        return bool(frame and (not frame.layer.data.depths or self.scene and self.scene.section
                               and (self.scene.slice_view or self.scene.plane_visible)))

    def suggestions(self, maps):
        groups = self.editor.groups(maps)
        if not groups:
            groups = [tr("Sections" if maps else "Spectra")]
        count = len(self.editor.names) if maps else len(self.editor.state.spectrum_order_ids)
        scene = self.scene
        label = "Scan section" if maps else ("XYZ mean" if scene and scene.show_mean else "Spectrum")
        return f"{tr(label)} {count+1}", groups

    def copy(self, maps, name, group):
        try:
            self.editor.copy_to_series(maps, name, group, self.scene)
            if maps:
                self.pending_copy = (name, group)
                self.refresh()
                self.status(self.editor.progress)
            else:
                self.copied(False, name, group)
        except Exception as exc:
            self.status(tr(str(exc)))

    def copied(self, maps, name, group):
        if self.scene and not maps:
            self.scene.assignments = self.editor.assignments()
        self.renderer.copied(maps, group)
        self.repaint()
        self.status(tr("Copied") + " · " + group + " / " + name)

    def repaint(self):
        self.refresh()
        self.renderer.display(self._controls["plot"], True, None)

    def toggle_volume(self):
        if self.scene:
            self.scene.toggle_slice()
            self.repaint()
        else:
            self.request(self.editor.prepare_volume)

    def whole(self):
        if self.scene:
            if self.scene.selection:
                self.scene.switch_trace()
                self.repaint()
        else:
            self.request(self.editor.whole)

    def volume_action(self, action):
        if self.editor.busy or not self.scene:
            return
        if callable(action):
            action()
            self.repaint()
        elif action=="section":
            self.scene.slice_view = True
            self.repaint()
        elif action in ("mean","identify"):
            self.scene.show_mean = True
            self._keep("identify" if action=="identify" else True)

    def scroll(self, delta):
        if self.scene and delta and not self.editor.busy:
            self.scene.scroll(delta)
            self.repaint()

    def _display(self, item, enabled, value):
        state = (enabled, value)
        if self._sent.get(item.id) == state and (item.kind != "canvas" or self._frame is self.editor.preview):
            return
        self.renderer.display(item, enabled, value)
        self._sent[item.id] = state

    def status(self, message):
        self._display(self._controls["status"], True, message)

    def draw(self, canvas, width, height):
        if self.scene:
            self.scene.draw(canvas, width, height)
            return
        frame = self.editor.preview
        if self._line_frame is not frame or self._line_width != width:
            self._line_frame, self._line_width, self._line = frame, width, None

        def line(axis, values, pixels):
            if self._line is None:
                self._line = plot_line(axis, values, pixels)
            return self._line
        self.area = draw(canvas, width, height, frame, self.box, line=line, band=self.drag_band,
                         style=getattr(self.editor,"plot_style",None))
        self.trace = trace_rect(width, height, self.editor.plot_style) if self.area else None
        if self.area and hasattr(self.editor,"assignments"):
            section = frame.layer.data.section
            draw_locations(canvas, self.area, self.editor.assignments(), int(width*.48), height,
                           section[1:4] if section else None)

    def _band(self):
        if not self.editor.embedded or not hasattr(self.renderer, "series_controls"):
            self.request(self.editor.band, self.renderer.value("low"), self.renderer.value("high"))
            return
        low, high = self.editor.preview.layer.band
        text = self.renderer.prompt(tr("Band (cm⁻¹)"), tr("Enter one shift or two limits separated by a space."),
                                    str(low) if low == high else f"{low} {high}")
        if text is None:
            return
        bounds = text.split()
        if len(bounds) not in (1, 2):
            self.status(tr("Enter a valid Raman shift interval."))
            return
        self.request(self.editor.band, bounds[0], bounds[-1])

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

    def identify(self):
        if self.editor.preview and not self.editor.busy:
            self._keep("identify")

    def _keep(self, add):
        try:
            if add and self.scene:
                self.editor.preview = self.scene.selected_frame(self.editor.preview)
            self.editor.accept(bool(add))
        except Exception as exc:
            self.status(tr(str(exc)))
            return
        self.renderer.finish(add)

    def request(self, operation, *args):
        try:
            operation(*args)
            if operation == self.editor.stop or (self.pending_copy and self.editor.busy and self.editor._job[0]!=-1):
                self.pending_copy = None
            if self.editor.preview is None:
                self.scene = None
        except Exception as exc:
            self.status(tr(str(exc)))
            return
        self.refresh()
        self.status(self.editor.progress)

    def tick(self):
        if self.editor.busy:
            try:
                completed = self.editor.poll()
                if not self.editor.busy:
                    frame = self.editor.preview
                    if self.pending_copy:
                        values, self.pending_copy = self.pending_copy, None
                        if completed:
                            self.copied(True,*values)
                            return
                    if completed and getattr(self.editor,"section_result",None) is not None:
                        result, self.editor.section_result = self.editor.section_result, None
                        import json
                        scene = self.scene
                        scene.roi = json.loads(result.section_info)[1]
                        scene.selection, scene.show_mean, scene.trace_cache = result.spectrum, False, None
                        self.repaint()
                        self.status("")
                        return
                    if completed and frame:
                        self.scene = frame.volume
                        if self.scene:
                            self.editor.preview = replace(frame,volume=None)
                            if frame.section_info:
                                import json
                                controls, roi = json.loads(frame.section_info)
                                self.scene.set_plane(*controls)
                                self.scene.roi = roi
                                self.scene.selection = frame.spectrum
                                self.scene.show_mean = False
                                self.scene.slice_view = True
                            elif not frame.whole_volume:
                                state = self.editor.state
                                meta = state.sample_metadata.get(state.active_spectrum_key,{}) if state else {}
                                self.scene.show_mean = meta.get("map_id") != frame.layer.data.uid
                        elif frame.layer.data.depths and "volume" in self._controls and hasattr(self.renderer,"series_controls"):
                            self.editor.prepare_volume()
                    self.refresh()
                self.status(self.editor.progress or getattr(self.editor.preview, "origin", ""))
            except Exception as exc:
                self.pending_copy = None
                self.refresh()
                self.status(tr(str(exc)) or type(exc).__name__)

    def _channel(self, x):
        left, right, _, _ = self.trace
        axis = self.editor.preview.layer.data.axis
        shift = min(axis)+(max(axis)-min(axis))*(x-left)/(right-left)
        return min(axis, key=lambda value: abs(value-shift))

    def press(self, x, y):
        if self.editor.busy:
            return
        if self.scene:
            self.scene.press(x,y)
            return
        if self.trace and not self.editor.busy:
            left, right, top, bottom = self.trace
            if left <= x <= right and top <= y <= bottom:
                self.anchor = self._channel(x)
                self.drag_band = (self.anchor, self.anchor)
                return
        if self.area:
            self.start = self.area.cell(x, y)
            self.box = drag_box(self.start, self.start) if self.start else None

    def move(self, x, y):
        if self.editor.busy:
            return
        if self.scene:
            self.scene.move(x,y)
            return
        if self.drag_band and self.trace:
            self.drag_band = tuple(sorted((self.anchor, self._channel(x))))
            return
        if self.area and self.start:
            self.box = drag_box(self.start, self.area.cell(x, y, True))

    def release(self, x, y):
        if self.editor.busy:
            return
        if self.scene:
            self.scene.release(x,y)
            roi, self.scene.pending_roi = self.scene.pending_roi, None
            if roi:
                self.request(self.editor._request,-2,self.scene.selection_task(self.editor.preview,roi))
            return
        self.move(x, y)
        if self.drag_band:
            band, self.drag_band = self.drag_band, None
            self.request(self.editor.band, *band)
            return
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


def phase_legend(canvas,mid,height,recipe):
    columns = min(3,len(recipe))
    cell = (mid-20)/columns
    for j,phase in enumerate(recipe[:columns*2]):
        x,y = 13+cell*(j%columns),height-37+19*(j//columns)
        canvas.box(x,y-5,x+10,y+5,phase.color,0)
        name = phase.name if j<5 or len(recipe)<=6 else f"+{len(recipe)-5}"
        canvas.text(x+15,y,name[:max(4,int((cell-18)/8))],"left")


def phase_ticks(canvas,width,height,axis,recipe,style=None):
    x0,x1,y0,y1 = trace_rect(width,height,style)
    low,high = min(axis),max(axis)
    for phase in recipe:
        for _,i,_ in phase.lines:
            x = x0+(axis[i]-low)/(high-low)*(x1-x0)
            canvas.line([(x,y1-14),(x,y1-1)],phase.color,3)


def draw_locations(canvas, area, assignments, mid, height, geometry=None, *, slice_view=False):
    from vibrational_finder.services.volume_section import section_pixel
    labels = []
    for _, roi, xyz, name, _ in assignments:
        if roi is not None and not slice_view:
            l,t,r,b = area.outline(roi)
            canvas.box(l,t,r,b,"#00cbdf",2)
            px,py = (l+r)/2,(t+b)/2
        elif geometry and xyz is not None:
            pixel = section_pixel(xyz, *geometry)
            if pixel is None:
                continue
            x,y = pixel
            if not (-.5 <= x < area.columns-.5 and -.5 <= y < area.rows-.5):
                continue
            px = area.x + (x+.5)*area.w/area.columns
            py = area.y + (y+.5)*area.h/area.rows
        else:
            continue
        canvas.box(px-4,py-4,px+4,py+4,"#ffffff",0)
        canvas.box(px-3,py-3,px+3,py+3,"#006b80",0)
        labels.append((px,py,name))
    phase_labels(canvas,labels,mid,height)


def phase_labels(canvas,labels,mid,height):
    occupied = []
    for x,y,name in labels:
        text = name if len(name)<=26 else name[:25]+"…"
        half = min(mid/2-8,len(text)*4+7)
        cx = min(mid-half-4,max(half+4,x))
        cy = min(height-84,max(46,y-17))
        if any(abs(cy-v)<21 and abs(cx-u)<half+w for u,v,w in occupied):
            continue
        occupied.append((cx,cy,half))
        canvas.line([(x,y),(cx,cy)],"#006b80",1)
        canvas.box(cx-half,cy-10,cx+half,cy+10,"#ffffff",0)
        canvas.text(cx,cy,text)


def trace_rect(width, height, style=None):
    settings = (style or spectrum_style({}))[0]
    extra = min(76,width//10) if settings.right_axis_visible else 26
    top = 90 if settings.top_axis_visible else 49
    return int(width*.48)+min(80,width//8), width-extra, min(top,height//3), height-55


def draw(canvas, width, height, frame, box=None, *, line=plot_line, band=None, style=None):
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
    canvas.text(mid/2,17,tr("Phase contrast") if image.field else "RGB  ·  cm⁻¹" if image.rgb else tr("Mean band intensity"))
    canvas.image(area.x, area.y, w, h, image.raster(w, h))
    left, top, right, bottom = area.outline(box or frame.layer.box)
    for color, stroke in (("#101119", 4), ("#ffffff", 2)):
        canvas.box(left, top, max(left+2, right), max(top+2, bottom), color, stroke)
    canvas.text(mid/2, height-60, "X →     Y ↓     ·     " + tr("origin at top left"))
    if image.field:
        phase_legend(canvas,mid,height,image.recipe)
    elif image.rgb:
        for k,(idx,_,_,label) in enumerate(frame.layer.markers):
            if idx>=0:
                text = f"{'RGB'[k]}   {frame.layer.data.axis[idx]:.6g}   {label}"
                canvas.text(mid/2,height-42+16*k,text[:max(18,mid//8)])
    else:
        bar = max(1, mid-52)
        colors = b"".join(_COLORS[round(i * 255 / max(1, bar-1)) if image.low != image.high else 128]
                          for i in range(bar))
        canvas.image(26, height-42, bar, 9, colors * 9)
        canvas.text(26, height-16, f"{image.low:.5g}", "left")
        canvas.text(mid-26, height-16, f"{image.high:.5g}", "right")

    title = "Mean spectrum of the whole volume" if getattr(frame,"whole_volume",False) else "Selected spectrum"
    draw_spectrum(canvas, width, height, frame.layer.data.axis, frame.spectrum,
                  title, band or (None if image.rgb else frame.layer.band), line, style)
    if image.field:
        phase_ticks(canvas,width,height,frame.layer.data.axis,image.recipe,style)
    return area


def spectrum_style(stored):
    from vibrational_finder.plot_view_commands import resolve_plot_view_settings
    settings = resolve_plot_view_settings(stored)
    def color(value, fallback):
        return value if re.fullmatch("#[0-9A-Fa-f]{6}",str(value)) else fallback
    trace = "#000000" if stored.get("all_observed_black") else color(settings.observed_color,"#d81b60")
    grid = bytes.fromhex(color(settings.grid_color,"#8f969e")[1:])
    alpha = min(1,max(0,settings.grid_alpha))
    grid = "#"+bytes(round(255+(c-255)*alpha) for c in grid).hex()
    return settings,trace,grid,color(settings.axis_color,INK),color(settings.plot_border_color,INK)


def draw_spectrum(canvas, width, height, axis, values, title, band, line, style=None):
    settings,trace,grid,ink,border = style or spectrum_style({})
    mid = int(width*.48)
    canvas.line([(mid, 10), (mid, height-10)], GRID, 1)
    x0, x1, y0, y1 = trace_rect(width, height, style)
    xmin, xmax, ymin, ymax = min(axis), max(axis), min(values), max(values)
    if ymax == ymin:
        padding = max(abs(ymin)*.05, 1.)
        ymin, ymax = ymin-padding, ymax+padding
    raw_min,raw_max = ymin,ymax
    padding = (ymax-ymin)*.045
    ymin,ymax = ymin-padding,ymax+padding
    from vibrational_finder.plot_settings import plot_axis_label, plot_tick_levels
    def text(x,y,label,size,angle=0,anchor="center"):
        if hasattr(canvas,"axis_text"):
            canvas.axis_text(x,y,label,ink,size,angle,anchor)
        else:
            canvas.text(x,y,label,anchor)
    if settings.title_visible:
        text((mid+width)/2,16,tr(title),settings.title_font_size)
    if xmin < xmax and band:
        low, high = band
        start = x0+(max(xmin, low)-xmin)/(xmax-xmin)*(x1-x0)
        end = x0+(min(xmax, high)-xmin)/(xmax-xmin)*(x1-x0)
        canvas.box(start, y0, max(start+2, end), y1, "#008399" if low == high else "#fce4ed", 0)
    for horizontal,lo,hi,length,sides in (
        (True,xmin,xmax,x1-x0,("bottom","top")),
        (False,ymin,ymax,y1-y0,("left","right")),
    ):
        ticks = tuple(plot_tick_levels(settings,sides[0],lo,hi,length))
        def pixel(value):
            t = (value-lo)/(hi-lo) if hi!=lo else .5
            return x0+t*length if horizontal else y1-t*length
        if settings.grid_visible:
            for value,_ in ticks:
                p = pixel(value)
                canvas.line([(p,y0),(p,y1)] if horizontal else [(x0,p),(x1,p)],grid,settings.grid_width)
        for side in sides:
            if not getattr(settings,side+"_axis_visible"):
                continue
            sign = 1 if side in ("bottom","right") else -1
            base = {"bottom":y1,"top":y0,"left":x0,"right":x1}[side]
            def coord(p,d):
                return (p,base+sign*d) if horizontal else (base+sign*d,p)
            start,end = pixel(lo),pixel(hi)
            canvas.line([coord(start,0),coord(end,0)],ink,settings.axis_width)
            last = None
            for value,major in ticks:
                p = pixel(value)
                tick = settings.tick_length
                canvas.line([coord(p,0),coord(p,-tick if major else -tick/2)],ink,settings.axis_width)
                if major and getattr(settings,side+"_axis_values_visible"):
                    if last is None or abs(p-last)>settings.tick_font_size*(5 if horizontal else 1.65):
                        anchor = "center" if horizontal else "right" if side=="left" else "left"
                        text(*coord(p,14 if horizontal else 6),f"{value:.5g}",settings.tick_font_size,0,anchor)
                        last = p
            if getattr(settings,side+"_axis_label_visible"):
                label = plot_axis_label(settings,side,x_label=tr("Raman shift"),y_label=tr("Intensity"),y_unit="a.u.")
                caption = tr(label.text) + (f" ({label.units})" if label.units else "")
                text(*coord((start+end)/2,37 if horizontal else (x0-mid-14 if side=="left" else width-x1-14)),
                     caption,settings.label_font_size,0 if horizontal else 90)
    if settings.plot_border_visible and settings.plot_border_width:
        canvas.box(x0,y0,x1,y1,border,settings.plot_border_width)
    def height_at(v):
        return y0+(ymax-raw_max+v*(raw_max-raw_min))/(ymax-ymin)*(y1-y0)
    points = [(x0+u*(x1-x0), height_at(v)) for u, v in line(axis, values, max(1, x1-x0))]
    if len(points) == 1:
        x, y = points[0]
        canvas.box(x-3, y-3, x+3, y+3, trace, 0)
    else:
        canvas.line(points, trace, settings.observed_width)
    return xmin, xmax, ymin, ymax


def mean_caption(scene):
    if not scene:
        return "Whole map"
    return "Selected spectrum" if scene.show_mean and scene.selection else "XYZ mean"


def plane_caption(scene):
    return tr("Show section" if scene and not scene.plane_visible else "Hide section")


def scene_hint(scene):
    if not scene.slice_view and not scene.plane_visible:
        return tr("Drag to rotate the volume.")
    return tr("Select a point or drag a region. Scroll to move the section." if scene.slice_view else
              "Drag the volume or plane to rotate. Scroll to move the section.")


def extra_actions(scene):
    return ("remove", "cancel") if scene else ("band", "coordinates", "origin", "remove", "cancel")
