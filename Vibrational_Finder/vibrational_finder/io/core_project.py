"""Portable Raman projects. Core owns revisions, block storage and atomic publication."""
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
from itertools import pairwise
from math import isfinite, prod
from struct import pack
from tempfile import TemporaryDirectory

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.core.task_runtime import resource_host
from vibrational_finder.core.scientific_core_runtime import require_scientific_core
from . import project_sqlite as codec

require_scientific_core()
from scientific_core import ExternalSnapshot, ObjectRevision, RevisionId, RevisionRef, SchemaRef
from scientific_core.data import ArrayCatalog, ArrayDescriptor, ArraySource, GridSpec, ScientificAxis, ScientificDataDescriptor
from scientific_core.project import ProjectChange
from scientific_core.sdk import Application
from scientific_core.transport.chunks import ChunkResolver, ChunkStore


class Reader(codec._Reader):
    def __init__(self, file, path, lazy=False):
        super().__init__(None, path if lazy else None)
        self.file = file
        entries = file.arrays()
        self.index = {r.object_id.value: (r, desc) for r, desc, _ in entries}
        if len(entries) != len(self.index):
            raise ValueError("Duplicate Raman object.")
        self.versions = sorted(k for k in self.index if k.startswith("raman-v"))
        if any(name != f"raman-v{i:010}" for i, name in enumerate(self.versions, 1)):
            raise ValueError("Invalid Raman version history.")
        if not self.versions:
            raise ValueError("Not a Raman Core project.")

    def payload(self, name, limit):
        checkpoint()
        if name not in self.index:
            raise ValueError("Missing Raman object.")
        ref, desc = self.index[name]
        if desc.dtype != "u8" or desc.shape != (desc.content.size,) or not 0 < desc.content.size <= limit:
            raise ValueError("Invalid Raman object dimensions.")
        return self.file.read_array(ref, (slice(0, desc.content.size),), max_output_bytes=limit).payload

    def get(self, key, limit=codec.MAX_ASSET):
        raw = self.payload(codec._check_key(key), limit)
        self.total += len(raw)
        if self.total > codec.MAX_TOTAL or codec._digest(raw) != key:
            raise ValueError("Invalid Raman data or project size.")
        return raw

    def version(self, number=None):
        n = len(self.versions) if number is None else number
        if type(n) is not int or not 1 <= n <= len(self.versions):
            raise ValueError("Unknown Raman project revision.")
        row = json.loads(self.payload(f"raman-v{n:010}", 1024))
        if not isinstance(row, dict) or not isinstance(row.get("saved"), str) or "root" not in row:
            raise ValueError("Invalid Raman version metadata.")
        return codec.ProjectVersion(n, row["saved"]), codec._check_key(row["root"])


@contextmanager
def open_reader(path, lazy=False):
    with Application.open_project_file(path) as file:
        yield Reader(file, path, lazy)


class Writer(codec._Writer):
    def __init__(self, stack, journal, store, catalog, known):
        super().__init__(None, None, stack)
        self.journal, self.store, self.catalog = journal, store, catalog
        self.refs = dict(known)
        self.owners = {}
        self.rows = []
        self.position = journal.position
        self.expected = journal.app.store.current("raman").revision

    def publish(self, command, ref):
        """Commit this writer's staged arrays only against its original journal head."""
        change = ProjectChange(self.expected, (ref,), revisions=tuple(self.rows))

        def authorize(candidate):
            checkpoint()
            return candidate is change and ref in self.refs.values()

        with self.journal.project("raman") as session:
            return session.publish_result(command, change, expected_position=self.position,
                                          authorize=authorize)

    def add(self, name, blocks, shape, dtype, width, semantics=None, grid=None):
        if name in self.refs:
            return self.refs[name]
        ref = RevisionRef(self.journal.app.store.object_id(name), RevisionId("1"))
        manifest = self.store.write(blocks)
        desc = ArrayDescriptor(manifest.logical, shape, dtype, width, byte_order="little")
        if self.catalog is None:
            self.journal.stage_array(ref, desc, manifest, semantics=semantics, grid=grid)
        else:
            owner = self.owners.setdefault(manifest.logical, ChunkResolver(self.store, [manifest]))
            self.catalog.add(ArraySource(ref, owner, desc, semantics=semantics, grid=grid))
        snapshot = ExternalSnapshot(SchemaRef("raman.array", 1), manifest.logical)
        self.rows.append(ObjectRevision(ref, snapshot))
        self.refs[name] = ref
        return ref

    def put(self, payload):
        checkpoint()
        if not 0 < len(payload) <= codec.MAX_ASSET:
            raise ValueError("Invalid Raman asset size.")
        key = codec._digest(payload)
        self.add(key, (payload,), (len(payload),), "u8", 1)
        self.seen.add(key)
        return key

    def plugin_blocks(self, key, assets):
        for asset in assets:
            if not all(block in self.refs for block in asset.keys):
                asset.copy_to(self)

    def map_blocks(self, data):
        rows, cols, channels = data.shape
        dx, dy = data.pitch or (1., 1.)
        unit = "um" if data.pitch else "pixel"
        direction = -1 if data.axis[-1] < data.axis[0] else 1
        axes = (ScientificAxis("y", unit, 1), ScientificAxis("x", unit, 1),
                ScientificAxis("raman-shift", "cm-1", direction))

        vectors = (tuple(i * dy for i in range(rows)), tuple(i * dx for i in range(cols)), data.axis)
        if data.depths:
            axes = (ScientificAxis("z", "um", 1), *axes)
            vectors = (data.depths, *vectors)
        missing = None
        if data.section:
            # Stream the mask without allocating a byte for every channel of the entire cube.
            def masks():
                for left, right in data.section[-1]:
                    for count, value in ((left, 1), (right-left, 0), (cols-right, 1)):
                        for start in range(0, count*channels, codec.MAX_ASSET):
                            yield bytes([value])*min(codec.MAX_ASSET, count*channels-start)
            missing = self.add("missing-" + data.revision, masks(), data.shape, "u8", 1)
        self.grid("cube-" + data.revision, (r[-1] for r in data.all_blocks()),
                  data.dtype, ScientificDataDescriptor("intensity", "a.u.", axes), vectors, mask_ref=missing)

    def grid(self, name, blocks, dtype, labels, vectors, *, missing=None, sigma=None, unknown=None, mask_ref=None):
        """One layout for spectral traces, maps and volume acquisitions, C order."""
        if dtype not in ("f32", "f64") or len(labels.axes) != len(vectors):
            raise ValueError("Invalid grid dimensions or precision.")
        shape = tuple(len(v) for v in vectors)
        coords = []
        for axis, vector in zip(labels.axes, vectors):
            if (not len(vector) or not all(map(isfinite, vector)) or
                    any((b - a) * axis.direction <= 0 for a, b in pairwise(map(float, vector)))):
                raise ValueError("Invalid grid coordinate order.")
            raw = pack(f"<{len(vector)}d", *vector)
            coords.append(self.add("axis-" + codec._digest(raw), (raw,), (len(vector),), "f64", 8))

        def auxiliary(role, values, mask=True):
            if values is None:
                return None
            if len(values) != prod(shape):
                raise ValueError("Grid auxiliary shape mismatch.")
            if mask:
                raw = bytes(values)
                if len(raw) != len(values) or any(v > 1 for v in raw):
                    raise ValueError("Grid masks must contain bytes 0 or 1.")
            else:
                if not all(isfinite(x) and x >= 0 for x in values):
                    raise ValueError("Invalid grid uncertainty.")
                raw = pack(f"<{len(values)}d", *values)
            parts = (raw[i:i+codec.MAX_ASSET] for i in range(0, len(raw), codec.MAX_ASSET))
            return self.add(role + "-" + name, parts, shape, "u8" if mask else "f64", 1 if mask else 8)

        grid = GridSpec(tuple(coords), missing=mask_ref or auxiliary("mask", missing),
                        uncertainty=auxiliary("sigma", sigma, False), unknown=auxiliary("unknown", unknown))
        return self.add(name, blocks, shape, dtype, int(dtype[1:]) // 8, labels, grid)


def new_writer(stack, root):
    catalog = ArrayCatalog()
    app = stack.enter_context(Application(resolver=catalog, history_host=resource_host()))
    app.store.create("raman")
    blocks = ChunkStore(root / "blocks", max_block=codec.MAX_ASSET, max_total=1 << 44)
    journal = stack.enter_context(app.create_journal(root / "journal"))
    return Writer(stack, journal, blocks, catalog, {})


@contextmanager
def map_blocks(data):
    with Application.open_project_file(data.source) as file:
        ref, desc = next(((r, d) for r, d, _ in file.arrays() if r.object_id.value == "cube-" + data.revision),
                         (None, None))
        if not ref or desc.shape != data.grid_shape or desc.dtype != data.dtype or file.grid(ref) is None:
            raise ValueError("Invalid Raman grid.")
        def read(key, offset, size):
            stride = data.shape[2] * desc.item_size
            row, col = divmod(offset // stride, data.shape[1])
            z, row = divmod(row, data.shape[0])
            region = (slice(row, row+1), slice(col, col+size//stride), slice(0, data.shape[2]))
            if data.depths:
                region = (slice(z, z+1), *region)
            raw = file.read_array(ref, region, max_output_bytes=size).payload
            if codec._digest(raw) != key:
                raise ValueError("Raman grid checksum mismatch.")
            return raw
        yield read


class _SaveSession:
    """One disposable embedded journal per open document. The file remains authoritative."""
    def __init__(self):
        from threading import Lock
        from weakref import finalize

        self.lock = Lock()
        self.identity = self.journal = None
        self.stack = ExitStack()
        finalize(self, self.stack.close)

    def __deepcopy__(self, memo):
        return self

    def reset(self):
        self.identity = self.journal = None
        self.stack.close()

    @contextmanager
    def open(self, path, identity):
        with self.lock:
            try:
                if self.identity != identity or self.journal is None:
                    self.reset()
                    root = Path(self.stack.enter_context(TemporaryDirectory())) / "journal"
                    Application.restore_project_file(path, root, expected_id=identity)
                    self.journal = self.stack.enter_context(Application.open_journal(root, embedded=True, history_host=resource_host()))
                    self.identity = identity
                yield self.journal
            except BaseException:
                # A staged array or an applied command may not have reached the file.
                self.reset()
                raise


def store(state, path):
    with ExitStack() as stack:
        previous, identity, number = None, None, 1
        if path.exists():
            if not state._file_token or not state._file_token.startswith("scp:"):
                raise ValueError("Choose a new file name.")
            identity = state._file_token[4:]
            with Application.open_project_file(path, expected_id=identity) as file:
                reader = Reader(file, path)
                previous = reader.version()[1]
                known = {name: pair[0] for name, pair in reader.index.items()}
                number += len(reader.versions)
            cache = state._scp_session or _SaveSession()
            state._scp_session = cache
            journal = stack.enter_context(cache.open(path, identity))
            writer = Writer(stack, journal, journal.array_store(), None, known)
        else:
            cache = state._scp_session = _SaveSession()
            root = Path(stack.enter_context(TemporaryDirectory()))
            writer = new_writer(stack, root)
            journal = writer.journal
        key = codec.encode_sections(state, writer)
        if key == previous:
            return state._file_token
        name = f"raman-v{number:010}"
        raw = codec._json(dict(root=key, saved=datetime.now(timezone.utc).isoformat()))
        ref = writer.add(name, (raw,), (len(raw),), "u8", 1)
        writer.publish(name, ref)
        checkpoint()
        saved = journal.save_project_file(path, replace_id=identity)
        cache.identity = saved["file_id"]
        return "scp:" + cache.identity
