"""Shared map editor. Workers return immutable results. Only Apply edits the document."""
from __future__ import annotations

from contextlib import ExitStack, nullcontext
from tempfile import TemporaryDirectory
from uuid import uuid4
import json
from dataclasses import dataclass, replace
from struct import Struct
from threading import Event

from vibrational_finder.cancellation import current_cancel_event, current_task_progress, checkpoint
from vibrational_finder.core.map_results import MapResults
from vibrational_finder.core.task_runtime import run_core_task
from vibrational_finder.interface_model.language import tr
from vibrational_finder.models import ObservedSpectrum, SignalKind
from vibrational_finder.plugin_api.frontend import FrontendCapabilities
from vibrational_finder.services.project_maps import (
    MAX_MAPS, MapLayer, calibration, import_map, intensity_image, mean_spectrum,
)
from vibrational_finder.interface_model.map_view import Heatmap, drag_box


def _selection(layer):
    x, y, right, bottom = layer.box
    w, h = right - x, bottom - y
    if w == h == 1:
        return f"X {x}   Y {y}"
    return f"X {x}–{right-1}   Y {y}–{bottom-1}   ·   {layer.data.valid_count(layer.box)} px"


@dataclass(frozen=True)
class MapSelection:
    layer: MapLayer
    spectrum: tuple[float, ...]


@dataclass(frozen=True)
class MapPreview(MapSelection):
    heatmap: Heatmap
    origin: str = ""
    volume: object = None
    whole_volume: bool = False
    output_name: str = ""
    output_series: str = ""
    section_info: str = ""

    @property
    def selection(self):
        if self.whole_volume:
            return tr("Mean spectrum of the whole volume")
        text = _selection(self.layer)
        if self.layer.data.pitch:
            dx, dy = self.layer.data.pitch
            x, y, right, bottom = self.layer.box
            unit = tr("µm")
            text += f"   ·   {(x+right-1)*dx/2:g}, {(y+bottom-1)*dy/2:g} {unit}"
        return text

    @property
    def description(self):
        data = self.layer.data
        unit = tr("µm")
        pitch = f"   ·   {data.pitch[0]:g} × {data.pitch[1]:g} {unit}/px" if data.pitch else ""
        return (f"{data.shape[1]} × {data.shape[0]} px{pitch}   ·   {data.shape[2]} "
                f"{tr('channels')}   ·   {min(data.axis):g} – {max(data.axis):g} cm⁻¹")


def _coordinates(text):
    try:
        numbers = tuple(int(v) for v in text.replace(",", " ").split())
    except ValueError:
        numbers = ()
    if len(numbers) not in (2, 4):
        raise ValueError("Enter X Y for one pixel or X₁ Y₁ X₂ Y₂ for a rectangle.")
    return drag_box(numbers[:2], numbers[-2:])


def _spectrum(results, layer):
    # A spectral interval affects the image, never the spectrum of a rectangle.
    data = layer.data
    vector = Struct(f"<{data.shape[2]}d")
    raw = results.read(data, ("mean-spectrum", layer.box), (data.shape[2],),
                       lambda: vector.pack(*mean_spectrum(data, layer.box)))
    return vector.unpack(raw)


def extract_map(document, number, pixels=None):
    """Batch selection uses the desktop reduction without loading or drawing an image."""
    state, revision = document.state, document.revision
    layers = list(state.maps)
    if not 1 <= number <= len(layers):
        raise ValueError("Choose an existing map, starting at 1.")
    source = layers[number - 1]
    box = source.data.extent if pixels is None else _coordinates(pixels)
    layer = layers[number - 1] = replace(source, box=box)
    spectrum = run_core_task(lambda: _spectrum(document.map_results, layer), memory_bytes=128 << 20)
    if document.state is not state or document.revision != revision:
        raise ValueError("The project changed. Reopen Raman maps.")
    apply_maps(document, tuple(layers), MapSelection(layer, spectrum))


def apply_maps(document, layers, preview):
    if document.state.maps != layers:
        document.state.maps = layers
        document.mark_changed()
    if preview is not None:
        layer = preview.layer
        data = layer.data
        meta = {"map_id": data.uid, "map_revision": data.revision, "map_name": data.name,
                "roi_xyxy_exclusive": ",".join(map(str, layer.box)), "aggregation": "mean"}
        volume_mean = getattr(preview, "volume", None) is not None or getattr(preview,"whole_volume",False)
        if volume_mean:
            meta.update(aggregation="mean_xyz", z_count=str(len(data.depths)),
                        roi_xyxy_exclusive=",".join(map(str,data.extent)))
        elif data.depths:
            meta.update(z_index=str(data.plane), z_um=str(data.depths[data.plane]))
        if data.pitch:
            meta.update(x_step_um=str(data.pitch[0]), y_step_um=str(data.pitch[1]))
        title = (data.name+" · "+tr("Mean spectrum of the whole volume") if volume_mean
                 else f"{data.caption} · {_selection(layer)}")
        if getattr(preview, "section_info", ""):
            meta.update(aggregation="section_mean", section_geometry=preview.section_info)
            meta.pop("z_index", None)
            meta.pop("z_um", None)
            meta.pop("roi_xyxy_exclusive", None)
        trace = ObservedSpectrum(name=getattr(preview, "output_name", "") or title, kind=SignalKind.RAMAN,
                                 x=list(data.axis), y=list(preview.volume.mean if getattr(preview,"volume",None) else preview.spectrum))
        group = getattr(preview, "output_series", "")
        if group:
            from vibrational_finder.project_series import ProjectSeries
            target = next((g for g in document.state.series if g.name == group), None)
            if target is None:
                target = ProjectSeries.create(group)
                document.state.series.append(target)
            target.add_spectrum(trace.id)
        document.import_observed(trace, metadata=meta)


def document_maps(document, *, publish=nullcontext, embedded=False):
    """Both desktops use this editor. A host can guard publication with its own lock."""
    state, revision = document.state, document.revision

    original_maps = state.maps

    def apply(layers, preview):
        nonlocal original_maps, revision
        with publish(preview is not None):
            # An embedded view can outlive unrelated spectrum selections.
            stale = state.maps != original_maps if embedded else document.revision != revision
            if document.state is not state or stale:
                raise ValueError("The project changed. Reopen Raman maps.")
            apply_maps(document, layers, preview)
            original_maps, revision = state.maps, document.revision

    return MapWorkspace(state.maps, apply, document.map_results,state=state,linked=embedded)


class MapWorkspace:
    """One replaceable request. Superseded jobs cannot publish progress, results or errors."""
    def __init__(self, layers, apply, results=None, *,state=None,linked=False):
        self.state = state
        self.embedded = linked
        self._linked_key = None
        self._field = None
        self.show_phases = True
        self._layers = list(layers)
        self._results = results if results is not None else MapResults()
        self._apply = apply
        from vibrational_finder.plugin_host.scientific_sdk import instrument_project
        from vibrational_finder.core.cache import app_cache_dir
        from scientific_core import SchemaRef
        from scientific_core.commands.actions import Action
        from scientific_core.schema import SchemaDescriptor

        self._contexts = ExitStack()
        folder = self._contexts.enter_context(TemporaryDirectory(dir=app_cache_dir(), prefix="map-"))
        self._requests = {}
        self._retired = []
        self._schema = SchemaRef("raman.map.request", 1)

        def configure(app):
            app.schemas.register(SchemaDescriptor(self._schema, "Map request", "ascii"))
            app.schemas.register_validator(self._schema, lambda s: s.payload.decode() in self._requests)
            app.actions.register(Action("raman.map.reduce", "Calculate Raman map", self._schema),
                                 self._prepare, background=True)

        self.last_command = None
        self._project = self._contexts.enter_context(instrument_project(folder, create=True, configure=configure))
        self._job = None
        self._closed = False
        self.index = -1
        self.preview = None
        if layers and not (linked and self.follow_active()):
            self.open(0)

    def follow_active(self):
        if self.state is None:
            return False
        if self._linked_key == self.state.active_spectrum_key:
            if self.preview and not self.busy and self.preview.heatmap.recipe != self.recipe(self.preview.layer.data):
                self.redraw()
                return True
            return False
        self._linked_key = self.state.active_spectrum_key
        meta = self.state.sample_metadata.get(self._linked_key,{})
        for idx,layer in enumerate(self._layers):
            d = layer.data
            if d.uid != meta.get("map_id") or d.revision != meta.get("map_revision"):
                continue
            if d.depths and meta.get("aggregation")=="section_mean":
                trace = self.state.original_observed.get(self._linked_key)
                if not trace or tuple(trace.x)!=d.axis or len(trace.y)!=len(d.axis):
                    return False
                info = meta.get("section_geometry","")
                self._request(idx,lambda:replace(self._preview(layer),spectrum=tuple(trace.y),section_info=info))
                return True
            try:
                box = tuple(map(int,meta["roi_xyxy_exclusive"].split(",")))
                d.validate_box(box)
                plane = int(meta.get("z_index",d.plane))
                if not 0<=plane<(len(d.depths) or 1):
                    return False
            except (ValueError,TypeError,KeyError,AttributeError):
                return False
            def restore():
                data = replace(d,plane=plane) if plane!=d.plane else d
                image = layer.image if data is d else self._image(data,layer.band,lambda:intensity_image(data,layer.band))
                result = self._preview(replace(layer,data=data,image=image,box=box))
                if data.depths and meta.get("aggregation")=="mean_xyz":
                    from vibrational_finder.services.volume_section import volume_mean
                    return replace(result,spectrum=volume_mean(data),whole_volume=True)
                return result
            self._request(idx,restore)
            return True
        return False

    def recipe(self,data):
        from vibrational_finder.services.phase_map import phase_recipe
        rows = self.assignments(data)
        return phase_recipe(data,[r for row in rows for r in row[-1]],self.state.candidate_colors) if rows else ()

    def redraw(self):
        frame = self.preview
        self._request(self.index,lambda:replace(self._preview(frame.layer,spectrum=frame.spectrum),
                                                 whole_volume=frame.whole_volume))

    def toggle_phases(self):
        self.show_phases = not self.preview.heatmap.field
        if self.preview.layer.markers:
            self.preview = replace(self.preview,layer=replace(self.preview.layer,markers=()))
        self.redraw()

    def bind(self, renderer, capabilities=FrontendCapabilities()):
        from vibrational_finder.interface_model.map_view import MapInteraction

        return MapInteraction(self, renderer, capabilities)

    @property
    def names(self):
        return [f"{i+1}   ·   {item.data.name}" for i, item in enumerate(self._layers)]

    @property
    def busy(self):
        return self._job is not None

    @property
    def progress(self):
        if not self.busy:
            return ""
        done, total, key = self._job[3][0]
        return tr(key) + (f"  {done*100//total}%" if total else "")

    def _prepare(self, state, parameters):
        from scientific_core import ObjectId, ObjectRevision, RevisionId, RevisionRef, SchemaRef, Snapshot
        from scientific_core.project import ProjectChange

        key = parameters.payload.decode()
        operation, stop, progress, result = self._requests[key]
        cancel = current_cancel_event.set(stop)
        callback = current_task_progress.set(lambda *p: progress.__setitem__(0, p))
        try:
            checkpoint()
            frame = operation()
            checkpoint()
            layer = frame.layer
            data = json.dumps([layer.data.revision, layer.data.plane, layer.box, layer.band, layer.markers], allow_nan=False).encode()
            ref = RevisionRef(ObjectId("selection"), RevisionId(key))
            row = ObjectRevision(ref, Snapshot(SchemaRef("raman.map.selection", 1), data))
            result.append(frame)
            return ProjectChange(state.revision, (ref,), revisions=(row,))
        finally:
            current_cancel_event.reset(cancel)
            current_task_progress.reset(callback)

    def stop(self):
        if self._job:
            _, task, key, _ = self._job
            self._job = None
            self._requests[key][1].set()
            task.cancel()
            self._retired.append((key, task))

    def _request(self, index, operation):
        from scientific_core import Snapshot

        if self._closed:
            raise ValueError("Map workspace is closed.")
        self.stop()
        key = uuid4().hex
        progress = [(0, None, "Reading map…")]
        self._requests[key] = operation, Event(), progress, []
        session = self._project.session
        try:
            task = self._project.start("raman.map.reduce", key, session.current().revision,
                                       Snapshot(self._schema, key.encode()), memory_bytes=128 << 20)
        except Exception:
            self._requests.pop(key)
            raise
        self._job = index, task, key, progress
        task.poll()

    def poll(self):
        for key, prior in self._retired.copy():
            if prior.poll().phase in ("failed", "cancelled", "ready"):
                prior.close()
                self._requests.pop(key)
                self._retired.remove((key, prior))
        if self._job is None:
            return False
        index, task, key, _ = self._job
        update = task.poll()
        if update.phase not in ("ready", "failed", "cancelled"):
            return False
        self._job = None
        try:
            if update.phase == "cancelled":
                return False
            if update.phase == "failed":
                raise ValueError(update.error or "Map calculation failed.")
            task.commit()
            receipt, run_id = self._project.receipt(key)
            self.last_command = (key, receipt.revision, run_id)
            frame, = self._requests[key][3]
        finally:
            task.close()
            self._requests.pop(key)
        if index == -2:
            self.section_result = frame
            return True
        if index == -1:
            self._apply((*self._layers, frame.layer), None)
            self._layers.append(frame.layer)
            return True
        if index == len(self._layers):
            self._layers.append(frame.layer)
        else:
            self._layers[index] = frame.layer
        self.index, self.preview = index, frame
        return True

    def _image(self, data, interval, calculate):
        channels = data.channels(interval)
        key = ("mean-image", channels.start, channels.stop)
        return self._results.read(data, key, data.shape[:2], calculate)

    def _preview(self, layer, heatmap=None, spectrum=None):
        data = layer.data
        if heatmap is None:
            heatmap = Heatmap(layer.pixels(), data.shape, data.pitch, data.section[-1] if data.section else ())
            from vibrational_finder.services.phase_map import phase_field,phase_pixel
            recipe = self.recipe(data)
            if recipe:
                heatmap.recipe = recipe
                if self.show_phases and not layer.markers:
                    cache = self._field
                    if not cache or cache[:2]!=(data.revision,recipe):
                        cache = self._field = data.revision,recipe,phase_field(data,recipe)
                    heatmap.field = cache[2]
                    size = data.shape[0]*data.shape[1]
                    heatmap.rgb = bytearray()
                    for j in range(data.plane*size,(data.plane+1)*size):
                        if j%4096==0:
                            checkpoint()
                        heatmap.rgb.extend(phase_pixel(heatmap.field,j))
            if layer.markers:
                from vibrational_finder.services.volume_section import channel_values, mix_rgb
                vectors = channel_values(data, (i for i,*_ in layer.markers if i>=0))
                heatmap.rgb = [mix_rgb(layer.markers, lambda i: vectors[i][j]) for j in range(data.shape[0]*data.shape[1])]
        if spectrum is None:
            spectrum = _spectrum(self._results, layer)
        return MapPreview(layer, spectrum, heatmap)

    def import_file(self, path, shape, fields, axis_path=None):
        if len(self._layers) >= MAX_MAPS:
            raise ValueError("This Raman map exceeds the project limits.")

        def load():
            axis, pitch = calibration(shape[-1], *fields[:4], axis_path=axis_path)
            dz = None
            if len(shape) == 4:
                try:
                    dz = float(str(fields[4]).strip().replace(",", "."))
                except (ValueError, IndexError) as exc:
                    raise ValueError("Enter the Z step in µm.") from exc
            result = import_map(path, axis, pitch, dz=dz)
            if result.data.grid_shape != shape:
                raise ValueError("The map dimensions changed during import.")
            self._image(result.data, result.band, result.pixels)
            return self._preview(result)

        self._request(len(self._layers), load)

    def open_saved(self, uid):
        for index, layer in enumerate(self._layers):
            if layer.data.uid == uid:
                if index != self.index or self.busy:
                    self.open(index)
                return

    def open(self, index):
        layer = self._layers[index]
        self._request(index, lambda: self._preview(layer))

    @property
    def plot_style(self):
        from vibrational_finder.interface_model.map_view import spectrum_style
        return spectrum_style(self.state.ui.plot_view_settings if self.state else {})

    def assignments(self,data=None):
        """Accepted results are owned by spectra, never inferred from a matching map name."""
        if not self.state or (data is None and not self.preview):
            return ()
        data = data or self.preview.layer.data
        sources = {data.uid:data}
        if data.section:
            sources.update((item.data.uid,item.data) for item in self._layers if item.data.revision==data.section[0])
        if data.depths:
            sources.update((layer.data.uid,layer.data) for layer in self._layers
                           if layer.data.section and layer.data.section[0]==data.revision)
        rows = []
        for trace in tuple(self.state.raman_spectra):
            key = trace.id
            meta = self.state.sample_metadata.get(key,{})
            source = sources.get(meta.get("map_id"))
            if not source or meta.get("map_revision")!=source.revision:
                continue
            profile = self.state.profile_states.get(key)
            results = tuple(profile.selected_results) if profile else ()
            names = " + ".join(dict.fromkeys(r.candidate.name or r.candidate.entry_id for r in results))
            if not results and (meta.get("aggregation")=="mean_xyz" or
                                meta.get("roi_xyxy_exclusive")==",".join(map(str,source.extent))):
                continue
            names = names or trace.name
            if source.depths and meta.get("aggregation")=="section_mean":
                try:
                    from vibrational_finder.services.volume_section import plane
                    (a,t,p), (x,y,r,b) = json.loads(meta["section_geometry"])
                    sec = plane(source,a,t,p/100)
                    if not sec or not (0<=x<r<=sec.width and 0<=y<b<=sec.height):
                        continue
                    xyz = sec.point((x+r-1)/2,(y+b-1)/2)
                except (KeyError,ValueError,TypeError,OverflowError):
                    continue
                rows.append((key,None,xyz,names,results))
                continue
            try:
                box = tuple(map(int,meta["roi_xyxy_exclusive"].split(",")))
                source.validate_box(box)
                z = int(meta.get("z_index",0))
                if source.depths and not 0<=z<len(source.depths):
                    continue
            except (ValueError,TypeError,KeyError,AttributeError):
                continue
            whole = bool(source.depths and meta.get("aggregation")=="mean_xyz")
            xyz = None
            if (data.depths or data.section) and not whole:
                x,y = (box[0]+box[2]-1)/2,(box[1]+box[3]-1)/2
                if source.section:
                    from vibrational_finder.services.volume_section import at
                    _,origin,du,dv,_ = source.section
                    xyz = at(origin,du,x,dv,y)
                else:
                    dx,dy = source.pitch or (1,1)
                    xyz = (x*dx,y*dy,source.depths[z] if source.pitch else z)
            rows.append((key,box if source is data and not whole and z==data.plane else None,xyz,names,results))
        return tuple(rows)

    @property
    def changed(self):
        return self.state is not None and tuple(self._layers)!=self.state.maps

    def groups(self, maps):
        if maps:
            return list(dict.fromkeys(l.series for l in self._layers if not l.data.depths and l.series))
        return [g.name for g in self.state.series] if self.state else []

    def copy_to_series(self, maps, name, group, scene=None):
        name, group = name.strip(), group.strip()
        if not name or not group or len(name)>128 or len(group)>128:
            raise ValueError("Enter a name and a series (up to 128 characters).")
        if self.busy or not self.preview:
            raise ValueError("Wait for the current project operation to finish.")
        frame = self.preview
        if maps:
            if len(self._layers)>=MAX_MAPS:
                raise ValueError("This Raman map exceeds the project limits.")
            if any(l.series==group and l.data.name.casefold()==name.casefold() for l in self._layers):
                raise ValueError("This name already exists in the series.")
            layer = frame.layer
            if scene:
                from vibrational_finder.services.volume_section import extract
                section, markers = scene.section, scene.markers
                if not section:
                    raise ValueError("Choose a 2D section.")
                def build():
                    result = extract(layer, section, name)
                    return replace(frame, layer=replace(result, markers=markers, series=group))
            else:
                if layer.data.depths:
                    raise ValueError("Choose a 2D section.")
                def build():
                    data = replace(layer.data, uid=uuid4().hex, name=name)
                    return replace(frame, layer=replace(layer, data=data, series=group))
            self._request(-1, build)
            return
        ids = {key for g in self.state.series if g.name==group for key in g.spectrum_ids}
        if any(t.id in ids and t.name.casefold()==name.casefold() for t in self.state.raman_spectra):
            raise ValueError("This name already exists in the series.")
        if scene:
            frame = scene.selected_frame(frame)
        self._apply(tuple(self._layers), replace(frame, output_name=name, output_series=group))
        self._linked_key = self.state.active_spectrum_key

    def prepare_volume(self):
        from vibrational_finder.interface_model.volume_view import VolumeScene
        frame = self.preview
        rows = self.assignments()
        style = self.plot_style
        self._request(self.index, lambda: replace(frame, volume=VolumeScene(frame.layer, rows, style,frame.heatmap,None if frame.whole_volume else frame.spectrum)))

    def create_section(self, section, markers=()):
        from vibrational_finder.services.volume_section import extract
        if len(self._layers) >= MAX_MAPS:
            raise ValueError("This Raman map exceeds the project limits.")
        layer = self.preview.layer
        name = f"{tr('Scan section')} {len(self._layers)+1} · {layer.data.name}"[:1024]
        self._request(len(self._layers), lambda: self._preview(replace(extract(layer, section, name), markers=markers)))

    def select_plane(self, index):
        layer = self.preview.layer
        data = replace(layer.data, plane=index)
        if data.plane == layer.data.plane:
            return

        def calculate():
            image = self._image(data, layer.band, lambda: intensity_image(data, layer.band))
            return self._preview(replace(layer, data=data, image=image))

        self._request(self.index, calculate)

    def remove(self):
        self.stop()
        if self.index >= 0:
            del self._layers[self.index]
        self.index, self.preview = -1, None
        if self._layers:
            self.open(0)

    def select(self, box):
        frame = self.preview
        frame.layer.data.validate_box(box)
        self._request(self.index, lambda: self._preview(replace(frame.layer, box=box), heatmap=frame.heatmap))

    def origin(self, channel):
        from pathlib import Path

        frame = self.preview
        data = frame.layer.data
        x, y, right, bottom = frame.layer.box
        if right != x + 1 or bottom != y + 1:
            raise ValueError("Select a single pixel first.")
        if not 0 <= channel < len(data.axis):
            raise ValueError("Invalid channel index.")

        def inspect():
            value = frame.spectrum[channel]
            source = data.revision
            if isinstance(data.source, Path) and data.source.suffix.lower() == ".scp":
                from vibrational_finder.plugin_host.scientific_sdk import inspect_cell
                coords = (data.plane, y, x, channel) if data.depths else (y, x, channel)
                cell = inspect_cell(data.source, coords, name="cube-" + data.revision, trace=False)
                if cell["value"] != value:
                    raise ValueError("The project changed. Reopen Raman maps.")
                source = f"{data.revision[:12]} v{cell['revision']}"
            label = (f"{data.caption} · X {x} Y {y} · {data.axis[channel]:.7g} cm⁻¹ · "
                     f"I {value:.8g} · {source[:16]}")
            return replace(frame, origin=label)
        self._request(self.index, inspect)

    def whole(self):
        self.select(self.preview.layer.data.extent)

    def select_coordinates(self, text):
        self.select(_coordinates(text))

    def band(self, low, high):
        try:
            interval = tuple(float(str(v).strip().replace(",", ".")) for v in (low, high))
        except ValueError as exc:
            raise ValueError("Enter a valid Raman shift interval.") from exc
        frame = self.preview
        frame.layer.data.channels(interval)
        if frame.heatmap.field:
            self.show_phases = False
        elif interval == frame.layer.band and not frame.layer.markers:
            return

        def calculate():
            data = frame.layer.data
            image = self._image(data, interval, lambda: intensity_image(data, interval))
            return replace(self._preview(replace(frame.layer,band=interval,image=image,markers=()),
                                         spectrum=frame.spectrum),whole_volume=frame.whole_volume)

        self._request(self.index, calculate)

    def accept(self, add=False):
        if self.busy or self._closed or (add and self.preview is None):
            raise ValueError("Wait for the current project operation to finish.")
        self._apply(tuple(self._layers), self.preview if add else None)
        self.close()

    def close(self):
        self.stop()
        self._closed = True
        self._contexts.close()
        self._requests.clear()
        self._retired.clear()
        self._layers.clear()
        self.preview = self._apply = None
