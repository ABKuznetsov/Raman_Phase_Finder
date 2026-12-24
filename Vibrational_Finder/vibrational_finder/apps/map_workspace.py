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
    return f"X {x}–{right-1}   Y {y}–{bottom-1}   ·   {w*h} px"


@dataclass(frozen=True)
class MapSelection:
    layer: MapLayer
    spectrum: tuple[float, ...]


@dataclass(frozen=True)
class MapPreview(MapSelection):
    heatmap: Heatmap
    origin: str = ""

    @property
    def selection(self):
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
        if data.pitch:
            meta.update(x_step_um=str(data.pitch[0]), y_step_um=str(data.pitch[1]))
        trace = ObservedSpectrum(name=f"{data.name} · {_selection(layer)}", kind=SignalKind.RAMAN,
                                 x=list(data.axis), y=list(preview.spectrum))
        document.import_observed(trace, metadata=meta)


def document_maps(document, *, publish=nullcontext):
    """Both desktops use this editor. A host can guard publication with its own lock."""
    state, revision = document.state, document.revision

    def apply(layers, preview):
        with publish(preview is not None):
            if document.state is not state or document.revision != revision:
                raise ValueError("The project changed. Reopen Raman maps.")
            apply_maps(document, layers, preview)

    return MapWorkspace(state.maps, apply, document.map_results)


class MapWorkspace:
    """One replaceable request. Superseded jobs cannot publish progress, results or errors."""
    def __init__(self, layers, apply, results=None):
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

        self._project = self._contexts.enter_context(instrument_project(folder, create=True, configure=configure))
        self._job = None
        self._closed = False
        self.index = -1
        self.preview = None
        if layers:
            self.open(0)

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
            data = json.dumps([layer.data.revision, layer.box, layer.band], allow_nan=False).encode()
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
            if self._project.session.command_receipt(key) is None:
                raise ValueError("Map calculation was not committed.")
            frame, = self._requests[key][3]
        finally:
            task.close()
            self._requests.pop(key)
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
            heatmap = Heatmap(layer.pixels(), data.shape, data.pitch)
        if spectrum is None:
            spectrum = _spectrum(self._results, layer)
        return MapPreview(layer, spectrum, heatmap)

    def import_file(self, path, shape, fields, axis_path=None):
        if len(self._layers) >= MAX_MAPS:
            raise ValueError("This Raman map exceeds the project limits.")

        def load():
            axis, pitch = calibration(shape[-1], *fields, axis_path=axis_path)
            result = import_map(path, axis, pitch)
            if result.data.shape != shape:
                raise ValueError("The map dimensions changed during import.")
            self._image(result.data, result.band, result.pixels)
            return self._preview(result)

        self._request(len(self._layers), load)

    def open(self, index):
        layer = self._layers[index]
        self._request(index, lambda: self._preview(layer))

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
                cell = inspect_cell(data.source, (y, x, channel), name="cube-" + data.revision, trace=False)
                if cell["value"] != value:
                    raise ValueError("The project changed. Reopen Raman maps.")
                source = f"{data.revision[:12]} v{cell['revision']}"
            label = (f"{data.name} · X {x} Y {y} · {data.axis[channel]:.7g} cm⁻¹ · "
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
        if interval == frame.layer.band:
            return

        def calculate():
            data = frame.layer.data
            image = self._image(data, interval, lambda: intensity_image(data, interval))
            return self._preview(replace(frame.layer, band=interval, image=image), spectrum=frame.spectrum)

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
