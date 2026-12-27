"""RPFF v3. Each save publishes one immutable root in a Core-managed transaction."""

from __future__ import annotations

from array import array
from collections import UserList
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import sys
from uuid import uuid4

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.core.models import SignalKind
from vibrational_finder.core.scientific_core_runtime import require_scientific_core
from vibrational_finder.io.project_codec import decode_project_state, encode_project_state, _decode_observed
from vibrational_finder.io.scientific_artifact_codec import SCIENTIFIC_ASSET_KINDS
from vibrational_finder.models import ObservedSpectrum
from vibrational_finder.raman_product import require_raman_project

VERSION = 3
APP_ID = int.from_bytes(b"RPFF", "big")
BLOCK = 4096
MAX_ASSET = 64 << 20
MAX_TRACE = 256 << 20
MAX_TOTAL = 2 << 30
MAX_ITEMS = 10_000
_FOLDERS = {"spectra/observed", "spectra/processed", "references"}
_HEX = re.compile("[0-9a-f]{64}")
_SCHEMA = (
    "CREATE TABLE objects (digest TEXT PRIMARY KEY NOT NULL, payload BLOB NOT NULL)",
    "CREATE TABLE versions (id INTEGER PRIMARY KEY, saved TEXT NOT NULL, token TEXT NOT NULL, "
    "root TEXT NOT NULL REFERENCES objects(digest))",
)
_READS = {
    "schema": "SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL ORDER BY name",
    "head": "SELECT token FROM versions ORDER BY id DESC LIMIT 1",
    "current": "SELECT id, saved, token, root FROM versions ORDER BY id DESC LIMIT 1",
    "version": "SELECT id, saved, token, root FROM versions WHERE id=?",
    "history": "SELECT id, saved, token, root FROM versions ORDER BY id DESC LIMIT ?",
    "object": "SELECT payload FROM objects WHERE digest=?",
    "present": "SELECT 1 FROM objects WHERE digest=?",
}
_WRITES = {
    "put": "INSERT INTO objects(digest,payload) VALUES(?,?)",
    "publish": "INSERT INTO versions(saved,token,root) VALUES(?,?,?)",
}
_RECOVERY = {"settle": f"PRAGMA user_version={VERSION}"}


@dataclass(frozen=True, slots=True)
class ProjectVersion:
    number: int
    saved: str

    @property
    def label(self) -> str:
        try:
            local = datetime.fromisoformat(self.saved).astimezone()
        except (ValueError, TypeError, OverflowError, OSError) as exc:
            raise ValueError("Invalid project version.") from exc
        return f"№ {self.number}   ·   {local:%Y-%m-%d  %H:%M:%S}"


def initialize(path: Path):
    # SQLiteProvider opens existing databases only. Keep schema provisioning
    # confined to an unpublished empty file on the destination filesystem.
    try:
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("PRAGMA journal_mode=DELETE")
            db.execute(f"PRAGMA application_id={APP_ID}")
            db.execute(f"PRAGMA user_version={VERSION}")
            for sql in _SCHEMA:
                db.execute(sql)
    except sqlite3.Error as exc:
        raise OSError("Could not initialize the Raman project.") from exc


def _rows(tx, name, args=(), *, size=4096):
    for batch in tx.batches(name, args, batch_rows=1, row_bytes=size):
        yield from batch


def _one(tx, name, args=(), *, size=4096):
    rows = list(_rows(tx, name, args, size=size))
    if len(rows) != 1:
        raise ValueError(f"Missing RPFF {name}.")
    return rows[0]


@contextmanager
def _transaction(path, *, write=False):
    require_scientific_core()
    from scientific_core.contracts.families import ExtensionDescriptor
    from scientific_core.data import DATA_ACCESS, DataAccessError, GenerationConflict, SQLiteProvider
    from scientific_core.sdk import Application

    with path.open("rb") as stream:
        header = stream.read(100)
    if (header[:16] != b"SQLite format 3\0" or header[18:20] != b"\x01\x01"
            or int.from_bytes(header[68:72], "big") != APP_ID):
        raise ValueError("This is not a single-file Raman project.")
    if int.from_bytes(header[60:64], "big") != VERSION:
        raise ValueError("Unsupported Raman project version.")
    # SQLite may have to roll back a hot journal before the first read.
    journal = Path(str(path) + "-journal")
    recover = journal.is_file()
    writes = dict(_WRITES) if write else {}
    if recover:
        writes.update(_RECOVERY)
    descriptor = ExtensionDescriptor(DATA_ACCESS, "raman", "rpff", "v3", ("read", "write", "snapshot"))
    provider = SQLiteProvider(path, reads=_READS, writes=writes, max_value_bytes=MAX_ASSET + 4096)
    try:
        with Application() as app:
            source = app.data_source(descriptor, provider, authorize=lambda name, mode:
                                     name in _READS if mode == "read" else name in writes)
            if recover:
                # A crash before page spill can leave a cold journal that a
                # read alone ignores. Let SQLite retire it under its writer
                # lock without creating a project revision or deleting files.
                with source.transaction(write=True) as tx:
                    _validate_schema(tx)
                    if journal.is_file():
                        tx.write("settle", [()])
            with source.transaction(write=write) as tx:
                _validate_schema(tx)
                yield tx
                checkpoint()
    except GenerationConflict as exc:
        raise ValueError("Project changed on disk. Reopen it or save a copy.") from exc
    except DataAccessError as exc:
        raise OSError("Cannot access the Raman project. Check file integrity, permissions and disk space.") from exc


def _validate_schema(tx):
    if tuple(row[0] for row in _rows(tx, "schema")) != _SCHEMA:
        raise ValueError("Unexpected Raman project database schema.")


def _json(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _digest(data):
    return sha256(data).hexdigest()


def _check_key(key):
    if not isinstance(key, str) or not _HEX.fullmatch(key):
        raise ValueError("Invalid RPFF object identifier.")
    return key


def _read_object(tx, key, limit):
    checkpoint()
    (payload,) = _one(tx, "object", (_check_key(key),), size=limit)
    if type(payload) is not bytes or len(payload) > limit or _digest(payload) != key:
        raise ValueError("Corrupt Raman project object.")
    return payload


@contextmanager
def map_reader(path):
    """Open one consistent read transaction per region, not per pixel."""
    with reader_at(path) as reader:
        if reader.tx is None:
            yield reader.get
        else:
            yield lambda key, limit: _read_object(reader.tx, key, limit)


def map_entry(layer, image):
    entry = [layer.data.revision, layer.band, layer.box, image]
    if layer.data.depths:
        entry.append(layer.data.plane)
    if layer.markers or layer.series:
        entry.append({"rgb": layer.markers, "series": layer.series})
    return entry


def map_options(extra):
    options = extra.pop() if extra and isinstance(extra[-1], dict) else {}
    return extra, tuple(map(tuple, options.get("rgb", ()))), options.get("series", "")


def _store_maps(writer, layers):
    from vibrational_finder.services.project_maps import MAX_MAPS

    if len(layers) > MAX_MAPS or len({layer.data.uid for layer in layers}) != len(layers):
        raise ValueError("Invalid Raman map index.")
    index = []
    for layer in layers:
        data = layer.data
        image = layer.image
        if data.source != writer.existing:
            writer.map_blocks(data)
            image = layer.pixels()
        if data.source != writer.existing or not any(_rows(writer.tx, "present", (data.revision,))):
            writer.put(data.encode())
        if isinstance(image, bytes):
            image = writer.put(image)
        index.append(map_entry(layer, image))
    return index


def _load_maps(reader, index, path):
    from vibrational_finder.services.project_maps import MAX_MAPS, MapData, MapLayer

    if not isinstance(index, list) or len(index) > MAX_MAPS:
        raise ValueError("Invalid Raman map index.")
    layers = []
    try:
        for revision, band, box, image, *plane in index:
            plane, markers, series = map_options(plane)
            version, uid, name, shape, dtype, axis, pitch, keys, *depths = json.loads(reader.get(revision))
            if (version, len(depths), len(plane)) not in ((1, 0, 0), (2, 1, 1), (3, 1, 0)):
                raise ValueError("Unsupported Raman map format.")
            section = ()
            if version == 3:
                source, origin, du, dv, spans = depths[0]
                section = (source, tuple(origin), tuple(du), tuple(dv), tuple(map(tuple, spans)))
            data = MapData(uid, name, tuple(shape), dtype, tuple(axis), None if pitch is None else tuple(pitch),
                           tuple(keys), path, tuple(depths[0]) if version == 2 else (), plane[0] if plane else 0, section)
            if data.revision != revision or any(other.data.uid == uid for other in layers):
                raise ValueError("Invalid Raman map index.")
            layers.append(MapLayer(data, tuple(band), tuple(box), _check_key(image), markers, series))
    except (TypeError, OverflowError) as exc:
        raise ValueError("Invalid Raman map index.") from exc
    return tuple(layers)


def bind_saved_maps(layers, path):
    """Drop private import storage only after the standalone file is committed."""
    return tuple(replace(layer,
                         data=layer.data if layer.data.source == path else replace(layer.data, source=path),
                         image=_digest(layer.image) if isinstance(layer.image, bytes) else layer.image)
                 for layer in layers)


class _DeferredAxis(UserList):
    """Keep immutable block IDs until a plot or computation needs the samples."""

    @classmethod
    def deferred(cls, path, keys, count):
        axis = cls()
        axis.path, axis.keys, axis.count = path, keys, count
        del axis.data
        return axis

    @property
    def pending(self):
        return "data" not in vars(self)

    def __getattr__(self, name):
        if name != "data":
            raise AttributeError(name)
        with reader_at(self.path) as reader:
            values = reader.axis(self.keys, self.count)
        self.data = values
        return values

    def __deepcopy__(self, memo):
        if self.pending:
            return self.deferred(self.path, self.keys, self.count)
        return self.data.copy()

    def __len__(self):
        return self.count if self.pending else len(self.data)

    def __iter__(self):
        return iter(self.data)

    def __getitem__(self, index):
        return self.data[index]

    def copy(self):
        return self.data.copy()


def materialize(trace, reader=None):
    """Resolve both coordinates before changing selection or handing data to a plugin."""
    x, y = trace.x, trace.y
    if isinstance(x, _DeferredAxis) and isinstance(y, _DeferredAxis) and x.pending and y.pending and x.path == y.path:
        if reader is None:
            with reader_at(x.path) as opened:
                materialize(trace, opened)
            return
        trace.x, trace.y = reader.axis(x.keys, x.count), reader.axis(y.keys, y.count)
    elif isinstance(x, _DeferredAxis) or isinstance(y, _DeferredAxis):
        trace.x, trace.y = (v.data if isinstance(v, _DeferredAxis) else v for v in (x, y))


def deferred_axes(state):
    """All lazy coordinates owned by this revision, including original traces."""
    for trace in (*state.raman_spectra, *state.original_observed.values(),
                  *(profile.spectrum for profile in state.profile_states.values() if profile.spectrum)):
        for axis in (trace.x, trace.y):
            if isinstance(axis, _DeferredAxis) and axis.pending:
                yield axis


def rebind_axes(state, path):
    """After Save As, future reads belong to the new standalone file."""
    for axis in deferred_axes(state):
        axis.path = path


class _Writer:
    def __init__(self, tx, existing, stack):
        self.tx = tx
        self.existing = existing
        self.stack = stack
        self.sources = {}
        self.seen = set()
        self.total = 0

    def put(self, payload):
        checkpoint()
        if not 0 < len(payload) <= MAX_ASSET:
            raise ValueError("Invalid or oversized RPFF object.")
        key = _digest(payload)
        if key not in self.seen:
            if self.existing is None or not any(_rows(self.tx, "present", (key,))):
                self.tx.write("put", [(key, payload)])
            self.seen.add(key)
        return key

    def plugin_blocks(self, key, assets):
        for asset in assets:
            asset.copy_to(self)

    def maps(self, layers):
        return _store_maps(self, layers)

    def map_blocks(self, data):
        for _, _, _, _, raw in data.all_blocks():
            self.put(raw)

    def axis(self, values):
        if isinstance(values, _DeferredAxis) and values.pending:
            if values.path != self.existing:
                # Save As copies verified blocks directly, without expanding
                # every inactive measurement to lists of Python floats.
                if values.path not in self.sources:
                    self.sources[values.path] = self.stack.enter_context(reader_at(values.path))
                reader = self.sources[values.path]
                for key, size in _blocks(values.keys, values.count):
                    if key not in self.seen:
                        self.put(reader.block(key, size))
            return values.keys
        if len(values) > MAX_TRACE // 8:
            raise ValueError("RPFF trace is too large.")
        keys = []
        for start in range(0, len(values), BLOCK):
            data = array("d", values[start:start + BLOCK])
            if sys.byteorder != "little":
                data.byteswap()
            keys.append(self.put(data.tobytes()))
        return keys

    def store_trace(self, folder, key, trace):
        if folder not in _FOLDERS or trace.kind == SignalKind.FTIR:
            raise ValueError("Invalid Raman trace.")
        if not all(isinstance(value, str) for value in (trace.name, trace.x_unit, trace.y_unit, trace.source_path)):
            raise ValueError("Invalid RPFF trace metadata.")
        size = 8 * (len(trace.x) + len(trace.y))
        self.total += size
        if size > MAX_TRACE or self.total > MAX_TOTAL:
            raise ValueError("RPFF trace data exceeds the project budget.")
        data = dict(name=trace.name, kind=trace.kind.value, source_path=trace.source_path,
                    x_unit=trace.x_unit, y_unit=trace.y_unit, x=self.axis(trace.x), y=self.axis(trace.y),
                    nx=len(trace.x), ny=len(trace.y))
        return f"{folder}/{self.put(_json(data))}"

    def store_scientific_asset(self, kind, payload):
        if kind not in SCIENTIFIC_ASSET_KINDS:
            raise ValueError("Invalid Raman artifact kind.")
        return f"artifacts/{kind}/{self.put(payload)}"


def _blocks(keys, count):
    for start, key in zip(range(0, count, BLOCK), keys, strict=True):
        yield key, min(count - start, BLOCK) * 8


class _Reader:
    def __init__(self, tx, path=None):
        self.tx = tx
        self.path = path
        self.total = 0
        self.trace_bytes = 0

    def get(self, key, limit=MAX_ASSET):
        payload = _read_object(self.tx, key, limit)
        self.total += len(payload)
        if self.total > MAX_TOTAL:
            raise ValueError("RPFF data exceeds the project budget.")
        return payload

    def block(self, key, size):
        payload = self.get(key, 8 * BLOCK)
        if len(payload) != size:
            raise ValueError("Invalid Raman spectrum block.")
        return payload

    def axis(self, keys, count):
        values = []
        for key, size in _blocks(keys, count):
            part = array("d", self.block(key, size))
            if sys.byteorder != "little":
                part.byteswap()
            values.extend(part)
        return values

    def coordinates(self, keys, count, defer):
        if not isinstance(keys, list) or len(keys) != (count + BLOCK - 1) // BLOCK:
            raise ValueError("Invalid RPFF axis.")
        if defer:
            return _DeferredAxis.deferred(self.path, tuple(_check_key(k) for k in keys), count)
        return self.axis(keys, count)

    def load_trace(self, member, cls, *, materialized_role=None, materialized_kind="background"):
        folder, _, key = member.rpartition("/")
        if folder not in _FOLDERS:
            raise ValueError("Invalid RPFF trace path.")
        row = json.loads(self.get(key))
        if not isinstance(row, dict) or not all(isinstance(row.get(k), str) for k in
                ("name", "source_path", "kind", "x_unit", "y_unit")):
            raise ValueError("Invalid RPFF trace metadata.")
        kind = SignalKind(row["kind"])
        if kind == SignalKind.FTIR:
            raise ValueError("An RPFF project cannot contain infrared traces.")
        if materialized_role is not None and (
            folder != "spectra/processed" or kind != SignalKind.RAMAN or row["source_path"]
            or row["name"] != f"materialized-{materialized_kind}-{materialized_role}"
        ):
            raise ValueError("Invalid materialized Raman trace.")
        nx, ny = row.get("nx"), row.get("ny")
        if type(nx) is not int or type(ny) is not int or min(nx, ny) < 0 or 8 * (nx + ny) > MAX_TRACE:
            raise ValueError("Invalid RPFF axis length.")
        self.trace_bytes += 8 * (nx + ny)
        if self.trace_bytes > MAX_TOTAL:
            raise ValueError("RPFF trace data exceeds the project budget.")
        defer = self.path is not None and cls is ObservedSpectrum
        return cls(x=self.coordinates(row.get("x"), nx, defer), y=self.coordinates(row.get("y"), ny, defer),
                   name=row["name"],
                   source_path=row["source_path"], kind=kind, x_unit=row["x_unit"], y_unit=row["y_unit"])

    def load_scientific_asset(self, kind, member):
        folder, _, key = member.rpartition("/")
        if kind not in SCIENTIFIC_ASSET_KINDS or folder != f"artifacts/{kind}":
            raise ValueError("Invalid RPFF artifact reference.")
        return self.get(key)


def _version(tx, number=None):
    if number is None:
        row = _one(tx, "current")
    else:
        if type(number) is not int or not 1 <= number <= 2**63 - 1:
            raise ValueError("Invalid project version.")
        row = _one(tx, "version", (number,))
    return row


def history(path, limit=100):
    if type(limit) is not int or not 1 <= limit <= 10000:
        raise ValueError("Invalid version limit.")
    if Path(path).suffix.lower() == ".scp":
        with reader_at(Path(path)) as reader:
            n = len(reader.versions)
            return tuple(reader.version(i)[0] for i in range(n, max(0, n-limit), -1))
    with _transaction(Path(path)) as tx:
        return tuple(ProjectVersion(n, stamp) for n, stamp, _, _ in _rows(tx, "history", (limit,)))


def encode_sections(state, writer):
    manifest = encode_project_state(state, writer)
    if state.maps:
        manifest["raman_maps"] = writer.maps(state.maps)
    if any(len(manifest[key]) > MAX_ITEMS for key in ("spectra", "original_observed", "profile_states")):
        raise ValueError("Too many spectra in the Raman project.")
    # Each top-level section has its own identity. A view change only
    # publishes its settings and a small root, even for large result sets.
    profiles = manifest.pop("profile_states")
    sections = {name: writer.put(_json(value)) for name, value in manifest.items()}
    sections["profile_states"] = writer.put(_json({
        key: writer.put(_json(value)) for key, value in profiles.items()
    }))
    if state.plugin_data:
        from .plugin_assets import index
        sections["plugin_data"] = writer.put(index(state.plugin_data))
        writer.plugin_blocks(sections["plugin_data"], state.plugin_data)
    root = writer.put(_json(sections))
    return root


def store(state, path, *, new):
    """Update an existing project only if the caller opened its current generation."""
    with _transaction(path, write=True) as tx, ExitStack() as stack:
        previous = None
        if not new:
            if not state._file_token:
                raise ValueError("Choose a new file name.")
            tx.generation("head", expected=state._file_token)
            previous = _version(tx)[3]
        writer = _Writer(tx, None if new else path, stack)
        root = encode_sections(state, writer)
        if previous == root:
            return state._file_token
        return publish(tx, root)


def publish(tx, root):
    token = uuid4().hex
    tx.write("publish", [(datetime.now(timezone.utc).isoformat(), token, root)])
    return token


@contextmanager
def reader_at(path, lazy=False):
    if path.suffix.lower() == ".scp":
        from .core_project import open_reader
        with open_reader(path, lazy) as reader:
            yield reader
    else:
        with _transaction(path) as tx:
            yield _Reader(tx, path if lazy else None)


def _index(reader, revision):
    root = reader.version(revision)[1] if reader.tx is None else _version(reader.tx, revision)[3]
    sections = json.loads(reader.get(root, 65536))
    if not isinstance(sections, dict) or not {"spectra", "project_id", "profile_states", "ui"} <= sections.keys():
        raise ValueError("Invalid RPFF project index.")
    return sections


def decode_sections(reader, sections):
    manifest = {name: json.loads(reader.get(key)) for name, key in sections.items() if name != "plugin_data"}
    profiles = manifest["profile_states"]
    if not isinstance(profiles, dict) or len(profiles) > MAX_ITEMS:
        raise ValueError("Invalid RPFF profile index.")
    manifest["profile_states"] = {name: json.loads(reader.get(key)) for name, key in profiles.items()}
    if not isinstance(manifest["spectra"], list) or len(manifest["spectra"]) > MAX_ITEMS:
        raise ValueError("Invalid RPFF spectrum index.")
    originals = manifest.get("original_observed", [])
    if not isinstance(originals, list) or len(originals) > MAX_ITEMS:
        raise ValueError("Invalid RPFF spectrum index.")
    return decode_project_state(manifest, reader)


def load(path, *, revision=None, lazy=False):
    with reader_at(path, lazy) as reader:
        sections = _index(reader, revision)
        state = decode_sections(reader, sections)
        if "plugin_data" in sections:
            from .plugin_assets import MAX_INDEX, decode
            state.plugin_data = decode(reader.get(sections["plugin_data"], MAX_INDEX), path)
        if "raman_maps" in sections:
            state.maps = _load_maps(reader, json.loads(reader.get(sections["raman_maps"])), path)
        require_raman_project(state)
        if lazy:
            for trace in state.raman_spectra:
                if trace.id == state.active_spectrum_key or (
                    state.ui.display_mode != "One" and trace.id in state.visible_observed_keys
                ):
                    materialize(trace, reader)
        state._file_token = (reader.tx.generation("head") if reader.tx is not None
                             else "scp:" + reader.file.info()["file_id"])
        return state


def read_result_run(path, output_id, *, revision=None):
    """Load one saved run and its inputs. Never decode unrelated payloads or maps."""
    from .scientific_artifact_codec import decode_scientific_artifacts
    from vibrational_finder.plugin_api.artifacts import MAX_SCIENTIFIC_ARTIFACTS

    with reader_at(Path(path)) as reader:
        key = _index(reader, revision).get("artifacts")
        rows = json.loads(reader.get(key)) if key else []
        if not isinstance(rows, list) or len(rows) > MAX_SCIENTIFIC_ARTIFACTS:
            raise ValueError("Invalid result index.")
        try:
            index = {row["ref"]["id"]: row for row in rows}
            if len(index) != len(rows):
                raise ValueError("Duplicate result ID.")
            if output_id not in index or not index[output_id].get("run_id"):
                raise ValueError("Select an output of a saved run.")
            run = index[output_id]["run_id"]
            pending = [uid for uid, row in index.items() if row.get("run_id") == run]
            needed = set()
            while pending:
                uid = pending.pop()
                if uid not in needed:
                    needed.add(uid)
                    pending.extend(ref["id"] for ref in index[uid]["inputs"])
        except (KeyError, TypeError, AttributeError) as exc:
            raise ValueError("Invalid result dependencies.") from exc
        return decode_scientific_artifacts([row for uid, row in index.items() if uid in needed], reader)


def read_spectrum(path, spectrum_id, *, revision=None):
    """Read one processed measurement without decoding the rest of the document."""
    with reader_at(Path(path)) as reader:
        rows = json.loads(reader.get(_index(reader, revision)["spectra"]))
        if not isinstance(rows, list) or len(rows) > MAX_ITEMS:
            raise ValueError("Invalid RPFF spectrum index.")
        for row in rows:
            if isinstance(row, dict) and row.get("id") == spectrum_id:
                return _decode_observed(row, reader, "project.spectra")
        raise KeyError(spectrum_id)
