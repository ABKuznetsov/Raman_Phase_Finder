"""One plugin namespace and one transaction per presentation command."""
from contextlib import contextmanager
from threading import get_ident

from vibrational_finder.io.plugin_assets import stage
from vibrational_finder.plugin_api.artifacts import (
    ARTIFACT_KINDS, MAX_SCIENTIFIC_ARTIFACTS, ScientificArtifact, SpectrumResult,
    artifact_kind, validate_artifacts,
)
from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.plugin_api.project_storage import (
    PROJECT_PUBLISH, PROJECT_READ, PROJECT_SCOPES, PROJECT_WRITE,
)
from vibrational_finder.project_series import new_project_object_id

_STANDARD = ARTIFACT_KINDS | {"map", "raman_maps", "spectra", "artifacts", "raman_map"}


class StorageSession:
    def __init__(self, authorization, assets, guard, *, selected=None):
        self.selected = selected
        self.method = authorization.method
        self.guard = guard
        self.allowed = {s for s in PROJECT_SCOPES if authorization.allows(s)}
        self.items = {a.info.name: a for a in assets if a.info.plugin_id == self.method.plugin_id}
        self.results = []
        self.maps = []
        self.changed = False

    @contextmanager
    def open(self):
        handle = _Handle(self)
        try:
            yield handle
        finally:
            handle.close()

    def commit(self, document):
        if not self.changed:
            return
        self.guard()
        from vibrational_finder.models import ObservedSpectrum, SignalKind
        from vibrational_finder.plugin_api.project_storage import result_group
        from vibrational_finder.project_model import append_observed_spectrum
        from vibrational_finder.services.project_maps import MAX_MAPS

        state = document.state
        original = state.plugin_data
        others = [a for a in original if a.info.plugin_id != self.method.plugin_id]
        merged = tuple(sorted([*others, *self.items.values()], key=lambda a: a.identity))
        if self.results or self.maps or merged != original:
            results = validate_artifacts((*state.artifacts, *self.results))
            if len(state.maps) + len(self.maps) > MAX_MAPS:
                raise ValueError("Too many Raman maps.")
            traces = []
            for result in self.results:
                if isinstance(result.payload, SpectrumResult) and result_group(result) is None:
                    view = result.payload.spectrum
                    trace = ObservedSpectrum(x=list(view.x), y=list(view.y), name=result.title,
                                             kind=SignalKind.RAMAN, x_unit=view.x_unit, y_unit=view.y_unit)
                    traces.append((trace, result.ref.id))
            for trace, origin in traces:
                append_observed_spectrum(state, trace)
                state.sample_metadata[trace.id] = {"source_artifact": origin}
            state.plugin_data = merged
            state.artifacts = results
            state.maps += tuple(self.maps)
            document.mark_changed()
            if traces:
                document.sync_spectrum_index()
            self.results.clear()
            self.maps.clear()
        self.changed = False


class _Handle:
    def __init__(self, session):
        self._session = session
        self._thread = get_ident()

    def close(self):
        self._session = None

    def _require(self, scope):
        session = self._session
        if session is None or self._thread != get_ident() or scope not in session.allowed:
            raise PermissionError("Plugin project storage access denied.")
        session.guard()
        return session

    def publish(self, title, payload, *, inputs=(), parameters=None, link_selected=False):
        session = self._require(PROJECT_PUBLISH)
        provenance = {}
        if link_selected:
            from vibrational_finder.plugin_host.background_history import background_input_digest
            selected = session.selected
            if not selected or not selected.spectrum_id or selected.spectrum is None:
                raise PermissionError("Linking a result requires permission to read the selected spectrum.")
            provenance = dict(source_spectrum_id=selected.spectrum_id, input_digest=background_input_digest(selected.spectrum))
        if len(session.results) >= MAX_SCIENTIFIC_ARTIFACTS:
            raise ValueError("Too many scientific results.")
        ref = ArtifactRef(artifact_kind(payload), new_project_object_id("artifact"))
        result = ScientificArtifact(ref, title, session.method, payload, inputs=inputs,
                                    parameters={} if parameters is None else parameters, **provenance)
        self._require(PROJECT_PUBLISH)
        session.results.append(result)
        session.changed = True
        return ref

    def publish_map(self, name, blocks, *, axis, pitch=None):
        from tempfile import TemporaryFile
        from vibrational_finder.cancellation import checkpoint
        from vibrational_finder.services.project_maps import MAX_MAP_BYTES, MAX_MAPS, read_map_stream

        session = self._require(PROJECT_PUBLISH)
        if len(session.maps) >= MAX_MAPS or type(name) is not str or not name.strip() or len(name) > 1024:
            raise ValueError("Invalid map name or too many maps.")
        with TemporaryFile() as stream:
            for block in blocks:
                checkpoint()
                if type(block) is not bytes or stream.tell() + len(block) > MAX_MAP_BYTES + 65536:
                    raise ValueError("Invalid NPY stream.")
                stream.write(block)
            stream.seek(0)
            layer = read_map_stream(name, stream, tuple(axis), None if pitch is None else tuple(pitch))
        self._require(PROJECT_PUBLISH)
        session.maps.append(layer)
        session.changed = True
        return layer.data.uid

    def list(self):
        items = self._require(PROJECT_READ).items
        return tuple(items[name].info for name in sorted(items))

    def read(self, name, offset, size):
        return self._require(PROJECT_READ).items[name].read(offset, size)

    def put(self, name, blocks, *, format_id, schema_version, metadata=None):
        session = self._require(PROJECT_WRITE)
        if isinstance(format_id, str) and format_id.removeprefix("raman.").removeprefix("core.") in _STANDARD:
            raise ValueError("Use publish() or publish_map() for standard scientific results.")
        item = stage(session.method.plugin_id, session.method.version, name, blocks,
                     format_id=format_id, schema_version=schema_version, metadata=metadata)
        self._require(PROJECT_WRITE)
        session.items[name] = item
        session.changed = True
        return item.info

    def remove(self, name):
        session = self._require(PROJECT_WRITE)
        del session.items[name]
        session.changed = True
