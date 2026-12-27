"""Project-wide undo. Core owns the immutable project. RPFF is an asynchronous recovery copy."""
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import closing, ExitStack
from dataclasses import dataclass, replace
import json
from pathlib import Path
from vibrational_finder.io import project_sqlite as codec
import logging
import sqlite3
from uuid import uuid4


def _lease(root):
    db = sqlite3.connect(root / "lease.db", timeout=0, check_same_thread=False)
    try:
        db.execute("BEGIN EXCLUSIVE")
    except Exception:
        db.close()
        raise
    return db


def recover_document():
    """Reopen one abandoned, committed edit as an independent project."""
    from vibrational_finder.core.cache import app_cache_dir
    from vibrational_finder.core.app_paths import app_data_root
    from vibrational_finder.io import load_project, save_project

    for marker in app_cache_dir().glob("workspace-*/confirmed"):
        root = marker.parent
        if root.is_symlink() or marker.is_symlink() or not (root / "lease.db").is_file():
            continue
        try:
            with closing(_lease(root)):
                revision = int(marker.read_text())
                state = load_project(root / "changes.rpff", revision=revision)
                state._file_token = None
                state._legacy_archive = False
                folder = app_data_root() / "Recovered"
                folder.mkdir(parents=True, exist_ok=True)
                path = folder / (root.name + ".rpff")
                save_project(state, path, overwrite=False)
                load_project(path)
                marker.unlink()
                # The verified recovered project is now the durable copy.
                for temporary in (root / "changes.rpff", root / "undo.db"):
                    try:
                        temporary.unlink(missing_ok=True)
                    except OSError:
                        logging.warning("Could not remove recovered working file %s", temporary)
                return path
        except sqlite3.OperationalError:
            continue
        except Exception:
            logging.exception("Unable to recover %s", root)
    return None


RECOVERY_LABELS = {
    "pending": "Saving recovery copy…",
    "failed": "Recovery copy failed. Retry",
    "durable": "",
}


class _Coordinates:
    """Read-only snapshot of a numeric list. Only the reference array is new memory."""
    __slots__ = ("values", "__weakref__")

    def __init__(self, axis):
        from struct import calcsize
        from weakref import finalize
        from vibrational_finder.core.task_runtime import resource_host

        with ExitStack() as stack:
            stack.enter_context(resource_host().memory.reserve(len(axis) * calcsize("P")))
            self.values = tuple(axis)
            finalize(self, stack.pop_all().close)

    def matches(self, axis):
        from operator import is_
        # Identity detects in-place edits, including replacement of +0.0 with -0.0.
        return len(axis) == len(self.values) and all(map(is_, axis, self.values))


class _Blocks(codec._Writer):
    """Reuse the portable project codec with Core object revisions as the block store."""

    def __init__(self, history, stack):
        super().__init__(None, None, stack)
        self.history = history
        self.added = {}
        self.axes = {}
        self.sources_by_id = {}
        self.deferred = {}

    def put(self, payload):
        if not 0 < len(payload) <= codec.MAX_ASSET:
            raise ValueError("Invalid project block size.")
        key = codec._digest(payload)
        if key not in self.history.known:
            self.added[key] = payload
        return key

    def axis(self, values):
        if isinstance(values, codec._DeferredAxis) and values.pending:
            self.deferred[tuple(values.keys)] = (values.path, values.count)
            return values.keys
        if not isinstance(values, list) or len(values) < 1024:
            return super().axis(values)
        previous = self.history.axes.get(id(values))
        if previous is not None and previous[0].matches(values):
            entry = previous
        else:
            entry = _Coordinates(values), super().axis(values)
        self.axes[id(values)] = entry
        return entry[1]

    def plugin_blocks(self, key, assets):
        # Keep immutable sources alongside the Core index, with no in-memory payload copy.
        self.plugin_key = key

    def maps(self, layers):
        # The cube is immutable and already has a verified block index, even before Save.
        index = []
        for layer in layers:
            data = layer.data
            self.sources_by_id[data.revision] = data
            self.put(data.encode())
            image = layer.image
            if isinstance(image, bytes) or image not in self.history.known:
                image = self.put(layer.pixels())
            index.append(codec.map_entry(layer, image))
        return index


class _Reader(codec._Reader):
    def __init__(self, history, *, exporting=False):
        super().__init__(None)
        self.history = history
        self.frozen = {tuple(keys): axis.values for axis, keys in history.axes.values()} if exporting else {}

    def coordinates(self, keys, count, defer):
        frozen = self.frozen.get(tuple(keys))
        if frozen is not None and len(frozen) == count:
            return frozen
        source = self.history.deferred.get(tuple(keys))
        if source and source[1] == count and not all(k in self.history.known for k in keys):
            return codec._DeferredAxis.deferred(source[0], tuple(keys), count)
        return self.axis(keys, count)

    def get(self, key, limit=codec.MAX_ASSET):
        ref = self.history.block_ref(codec._check_key(key))
        raw = self.history.revisions.get(ref).snapshot.payload
        self.total += len(raw)
        if len(raw) > limit or self.total > codec.MAX_TOTAL:
            raise ValueError("Invalid project block size.")
        return raw


@dataclass(frozen=True)
class HistoryTransfer:
    """Detached Save As plan. Deleted content stays private to this workspace."""
    path: Path
    assets: tuple
    cubes: tuple
    axes: tuple
    pending: Future | None

    def stage(self):
        # Drain readers of the old file on the save worker. Recovery failure
        # must not prevent an explicit save from rescuing the current revision.
        if self.pending is not None:
            wait((self.pending,))
        # Stream only file-backed objects missing from the new snapshot. The
        # temporary store has no project roots and survives recovery resets.
        if not (self.assets or self.cubes or self.axes):
            return
        if not self.path.exists():
            try:
                codec.initialize(self.path)
            except OSError:
                self.path.unlink(missing_ok=True)
                raise
        with codec._transaction(self.path, write=True) as tx, ExitStack() as stack:
            writer = codec._Writer(tx, self.path, stack)
            for asset in self.assets:
                asset.copy_to(writer)
            for data in self.cubes:
                writer.map_blocks(data)
            for keys, source, count in self.axes:
                writer.axis(codec._DeferredAxis.deferred(source, keys, count))


class DocumentHistory:
    def __init__(self, session, state, root, contexts, revisions):
        self.session = session
        self.revisions = revisions
        self.path = root / "changes.rpff"
        contexts.callback(_lease(root).close)
        self.marker = root / "confirmed"
        self.saved = 0
        self.current = None
        self.axes = {}
        self.known = set()
        self.recovery = False
        self.deferred = {}
        self._revision_axes = {}
        self.archives = {}
        self.copied_assets = set()
        contexts.callback(self.archives.clear)
        self.cubes = {}
        self.tail = None
        self.pending = {}
        self.persisted = set()
        self.rebuild = False
        self.copied = set()
        self.copied_axes = set()
        self.token = None
        contexts.callback(self.axes.clear)
        contexts.callback(self.cubes.clear)
        self.writer = contexts.enter_context(ThreadPoolExecutor(1, thread_name_prefix="raman-history"))
        self.record(state, "open")

    def block_ref(self, key):
        from scientific_core import RevisionId, RevisionRef
        return RevisionRef(self.session.object_id("block"), RevisionId(key))

    def entry(self, number=None):
        at = None if number is None else replace(self.session.current().revision, number=number)
        return json.loads(self.session.read("state", at=at).snapshot.payload)

    @property
    def revision(self):
        return self.session.current().revision.number - 1

    def _change(self, head, blocks, root, kind):
        from scientific_core import ObjectRevision, RevisionId, RevisionRef, SchemaRef, Snapshot
        from scientific_core.project import ProjectChange

        schema = SchemaRef("raman.block", 1)
        rows = [ObjectRevision(self.block_ref(k), Snapshot(schema, raw)) for k, raw in blocks.added.items()]
        ref = RevisionRef(self.session.object_id("state"), RevisionId(uuid4().hex))
        entry = dict(root=root, kind=kind, content=head.number)
        rows.append(ObjectRevision(ref, Snapshot(SchemaRef("raman.document", 2), codec._json(entry))))
        return ProjectChange(head, (ref,), revisions=tuple(rows))

    def prepare_edit(self, state, parameters):
        from vibrational_finder.interface_model.workspace_actions import update_section

        reader = _Reader(self)
        sections = json.loads(reader.get(self.entry()["root"]))
        kind = parameters.schema.type_id
        name, value = update_section(kind, json.loads(parameters.payload),
                                     json.loads(reader.get(sections["ui"])))
        with ExitStack() as stack:
            blocks = _Blocks(self, stack)
            sections[name] = blocks.put(codec._json(value))
            root = blocks.put(codec._json(sections))
        return self._change(state.revision, blocks, root, kind)

    def edit(self, key, snapshot, expected):
        previous = self.entry()["root"]
        self.session.invoke(key, uuid4().hex, expected, snapshot)
        entry = self.entry()
        reader = _Reader(self)
        root = entry["root"]
        sections = json.loads(reader.get(root))
        added = {k: reader.get(k) for k in (root, *sections.values()) if k not in self.known}
        self.known.update(added)
        # Workspace-only edits leave the trace objects unchanged.
        self._revision_axes[root] = self._revision_axes[previous]
        self._schedule(entry, added)
        from vibrational_finder.interface_model.workspace_actions import VISIBILITY, UI_FIELDS, SET_PROJECT_NOTE
        if key == SET_PROJECT_NOTE:
            return json.loads(reader.get(sections["tree_notes"]))
        if key == VISIBILITY:
            return set(json.loads(reader.get(sections["visible_observed_keys"])))
        return json.loads(reader.get(sections["ui"]))[UI_FIELDS[key]]

    def record(self, state, kind="edit"):
        head = self.session.current().revision
        with ExitStack() as stack:
            blocks = _Blocks(self, stack)
            root = codec.encode_sections(state, blocks)
        if state.plugin_data:
            self.archives[blocks.plugin_key] = state.plugin_data
        if kind == "sync" and root == self.entry()["root"]:
            self.deferred.update(blocks.deferred)
            self.cubes.update(blocks.sources_by_id)
            return
        change = self._change(head, blocks, root, kind)
        self.session.apply(uuid4().hex, change)
        entry = self.entry()
        self.axes.clear()
        self.axes.update(blocks.axes)
        self.known.update(blocks.added)
        self.cubes.update(blocks.sources_by_id)
        self.deferred.update(blocks.deferred)
        self._revision_axes[root] = tuple(blocks.deferred)
        if kind == "open" or not self.recovery:
            self.pending.update(blocks.added)
        else:
            self._schedule(entry, blocks.added, blocks.sources_by_id)

    @property
    def status(self):
        if self.tail is None:
            return "durable"
        if not self.tail.done():
            return "pending"
        return "failed" if self.tail.exception() is not None else "durable"

    def prepare_transfer(self, snapshot):
        private = self.path.with_name("undo.db")
        # Unpublished imports already have independent immutable backing.
        def external(item):
            return isinstance(item.source, Path) and item.source != private

        included = set(snapshot.plugin_data)
        maps = {layer.data.revision for layer in snapshot.maps}
        axes = {axis.keys for axis in codec.deferred_axes(snapshot)}
        return HistoryTransfer(
            private,
            tuple(dict.fromkeys(a for items in self.archives.values() for a in items
                                if external(a) and a not in included)),
            tuple(data for key, data in self.cubes.items() if external(data) and key not in maps),
            tuple((keys, source, count) for keys, (source, count) in self.deferred.items()
                  if source != private and keys not in axes and not self.known.issuperset(keys)),
            self.tail,
        )

    def bind_saved(self, snapshot, transfer):
        """Switch sources only after both writes succeed, preserving concurrent edits."""
        assets = {a: a for a in snapshot.plugin_data}
        maps = {layer.data.revision: layer.data for layer in snapshot.maps}
        if transfer is not None:
            # A queued recovery may still hold readers for the previous file.
            # It must release them before the caller can move or delete it.
            if self.tail is not None and self.tail is not transfer.pending:
                wait((self.tail,))
            assets.update((a, replace(a, source=transfer.path)) for a in transfer.assets)
            maps.update((data.revision, replace(data, source=transfer.path)) for data in transfer.cubes)
            for keys, _, count in transfer.axes:
                self.deferred[keys] = transfer.path, count
            for axis in codec.deferred_axes(snapshot):
                self.deferred[axis.keys] = axis.path, axis.count
            self.deferred = {keys: src for keys, src in self.deferred.items()
                             if not self.known.issuperset(keys)}
        if assets:
            for key, items in self.archives.items():
                self.archives[key] = tuple(assets.get(a, a) for a in items)
        self.cubes.update(maps)

    def _assets(self, sections):
        return self.archives[sections["plugin_data"]] if "plugin_data" in sections else ()

    def _maps(self, reader, sections):
        if "raman_maps" not in sections:
            return ()
        return json.loads(reader.get(sections["raman_maps"]))

    def _schedule(self, entry, added=None, sources=None):
        if not self.recovery:
            if added:
                self.pending.update(added)
            return
        reader = _Reader(self)
        sections = json.loads(reader.get(entry["root"]))
        assets = self._assets(sections)
        if sources is None:
            sources = {row[0]: self.cubes[row[0]] for row in self._maps(reader, sections)}

        axes = {keys: self.deferred[keys] for keys in self._revision_axes[entry["root"]]
                if keys in self.deferred and not self.known.issuperset(keys)}

        def publish():
            if added:
                self.pending.update(added)
            self._write(entry, sources, axes, assets)
        self.tail = self._submit(publish)

    def retry(self):
        if self.status == "failed":
            self._schedule(self.entry())
        return self.status

    def _submit(self, operation, *args):
        def run():
            try:
                return operation(*args)
            except Exception:
                logging.exception("Could not update Raman document history")
                raise
        future = self.writer.submit(run)
        # A failed write must not pin the entire project through its traceback.
        def release_traceback(done):
            error = done.exception()
            if error is not None:
                error.__traceback__ = None

        future.add_done_callback(release_traceback)
        return future

    def _checkpoint(self):
        if self.current is None or self.current[1] == self.saved:
            self.marker.unlink(missing_ok=True)
            return
        pending = self.marker.with_suffix(".tmp")
        pending.write_text(str(self.current[0]))
        pending.replace(self.marker)

    def saved_content(self, content):
        if not self.recovery:
            self.saved = content
            return
        pending = self.tail
        latest = self.entry()["content"]

        def update():
            self.saved = content
            if latest == content:
                self.marker.unlink(missing_ok=True)
                # This runs on the same queue as recovery writes. Keep undo in
                # Core and repopulate the disk copy only after another edit.
                self.path.unlink(missing_ok=True)
                self.current = self.token = None
                self.copied.clear()
                self.copied_assets.clear()
                self.copied_axes.clear()
                self.persisted.update(self.pending)
                self.pending.clear()
                self.rebuild = True
            elif pending is not None and pending.exception() is not None:
                raise RuntimeError("The newer recovery copy was not saved.")
            else:
                self._checkpoint()
        self.tail = self._submit(update)

    def _write(self, entry, sources, axes, assets):
        if self.token is None and not self.path.exists():
            try:
                codec.initialize(self.path)
            except OSError:
                self.path.unlink(missing_ok=True)
                raise
        with codec._transaction(self.path, write=True) as tx, ExitStack() as stack:
            if self.token is not None:
                tx.generation("head", expected=self.token)
            writer = codec._Writer(tx, self.path, stack)
            if self.rebuild:
                for key in self.persisted:
                    writer.put(self.revisions.get(self.block_ref(key)).snapshot.payload)
            for raw in self.pending.values():
                writer.put(raw)
            for keys, (path, count) in axes.items():
                if keys not in self.copied_axes:
                    writer.axis(codec._DeferredAxis.deferred(path, keys, count))
            for key, data in sources.items():
                if key not in self.copied:
                    writer.map_blocks(data)
            for asset in assets:
                if (asset.info.sha256, asset.keys) not in self.copied_assets:
                    asset.copy_to(writer)
            token = codec.publish(tx, entry["root"])
            number = codec._version(tx)[0]
        self.persisted.update(self.pending)
        self.pending.clear()
        self.rebuild = False
        self.copied_assets.update((a.info.sha256, a.keys) for a in assets)
        self.copied.update(sources)
        self.copied_axes.update(axes)
        self.token = token
        self.current = number, entry["content"]
        self._checkpoint()

    def available(self, direction):
        return bool(self.session.status()[direction])

    def project_view(self, entry=None, *, exporting=False):
        from vibrational_finder.services.project_maps import MapLayer

        reader = _Reader(self, exporting=exporting)
        sections = json.loads(reader.get((entry or self.entry())["root"]))
        restored = codec.decode_sections(reader, sections)
        restored.plugin_data = self._assets(sections)
        layers = []
        for key, band, box, image, *extra in self._maps(reader, sections):
            plane, markers, series = codec.map_options(extra)
            data = self.cubes[key]
            if plane and data.plane != plane[0]:
                data = replace(data, plane=plane[0])
            layers.append(MapLayer(data, tuple(band), tuple(box), reader.get(image), markers, series))
        restored.maps = tuple(layers)
        return restored

    def move(self, direction):
        if direction not in ("undo", "redo") or not self.available(direction):
            raise ValueError("No project edit available.")
        head = self.session.current().revision
        entry = self.entry(self.session.status()[direction])
        restored = self.project_view(entry)
        getattr(self.session, direction)(uuid4().hex, head)
        self._schedule(entry)
        return restored
