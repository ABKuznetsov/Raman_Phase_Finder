"""One Core navigation cursor per independently editable measurement."""
from contextlib import ExitStack
from dataclasses import asdict
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from time import monotonic
from vibrational_finder.cancellation import checkpoint, JobCancelled
from uuid import uuid4
from weakref import finalize

from .cache import app_cache_dir
from .scientific_core_runtime import require_scientific_core
from .task_runtime import drive_queue, resource_host
from vibrational_finder.processing_state import mutable_processing_value


class RecipeHistory:
    """Core owns order, branching, receipts and events. Keep large results by reference."""
    def __init__(self, state):
        require_scientific_core()
        from scientific_core.sdk import Application

        stack = ExitStack()
        self.close = finalize(self, stack.close)
        base = stack.enter_context(TemporaryDirectory(dir=app_cache_dir(), prefix="edit-"))
        self.session = stack.enter_context(Application.create_project(
            Path(base) / "journal", "recipe", history_host=resource_host()))
        self.events = self.session.subscribe()
        self.queue = self.session.preview_queue()
        self._active_request = None
        self.lock = Lock()
        self.pending = None
        self.operations = {}
        self.current = ()
        self.revision = state.revision
        for op in (*state.operations, *state.redo):
            self.record((*self.current, op))
        for _ in state.redo:
            self.move("undo", self.current[:-1])

    def change(self, head, op):
        from scientific_core import ObjectRevision, RevisionId, RevisionRef, SchemaRef, Snapshot
        from scientific_core.project import ProjectChange

        identifier = uuid4().hex
        ref = RevisionRef(self.session.object_id("step"), RevisionId(identifier))
        payload = dict(kind=op.kind, parameters=mutable_processing_value(op.parameters))
        if op.materialized is not None:
            payload.update(method=asdict(op.materialized.method), input=op.materialized.input_digest)
        data = json.dumps(payload, allow_nan=False, separators=(",", ":")).encode()
        revision = ObjectRevision(ref, Snapshot(SchemaRef("raman.operation", 1), data))
        return ProjectChange(head.revision, (ref,), revisions=(revision,))

    def preview(self, make, count, revision):
        """Freeze and check the numerical result off the UI thread, without publishing."""
        stop = Event()
        return drive_queue(lambda: self._prepare(make, count, revision, stop), stop)

    def _prepare(self, make, count, revision, stop):
        prepared = []

        def work(ctx, head):
            ctx.checkpoint()
            operation = make()
            ctx.checkpoint()
            prepared.append(operation)
            return self.change(head, operation)

        with self.lock:
            if self.revision != revision:
                raise ValueError("The processing input changed.")
            request = self.queue.request(work, memory_bytes=4096 + 32 * count)
            self._active_request = request
            self.pending = None

        # Let another slider update supersede work in Core's LatestPreview.
        # An older caller must never poll or cancel its successor.
        deadline = monotonic() + 30
        try:
            while not stop.is_set():
                checkpoint()
                with self.lock:
                    if request != self._active_request or revision != self.revision:
                        raise JobCancelled()
                    reply = self.queue.poll()
                    if reply is not None:
                        if reply.error:
                            raise ValueError(reply.error)
                        self.pending = prepared[0], reply.value
                        self._active_request = None
                        return prepared[0]
                    if not self.queue.busy:
                        raise JobCancelled()
                if monotonic() > deadline:
                    raise ValueError("Preview timed out. Retry when resources are available.")
                stop.wait(.005)
            raise JobCancelled()
        finally:
            with self.lock:
                if request == self._active_request:
                    self._cancel_active()

    def _cancel_active(self):
        if self._active_request is not None:
            self._active_request = None
            self.queue.cancel()

    def reject(self, operation):
        if operation is None:
            return
        with self.lock:
            if self.pending is not None and self.pending[0] is operation:
                self._discard()

    def _discard(self):
        self._cancel_active()
        if self.pending is not None:
            self.queue.reject(self.pending[1])
            self.pending = None

    def validate(self, operation):
        change = self.change(self.session.current(), operation)
        self.session.preview_change(change)
        return change

    def record(self, items, *, preview=None, change=None):
        with self.lock:
            if preview is not None:
                if self.pending is None or self.pending[0] is not preview:
                    raise ValueError("The preview became stale. Preview again.")
                _, proposal = self.pending
                change = proposal.change
                self.queue.accept(proposal, command_id=change.select[0].revision_id.value)
                self.pending = None
            else:
                self._discard()
                if change is None:
                    change = self.change(self.session.current(), items[-1])
                self.session.apply(change.select[0].revision_id.value, change)
            event, = self.events.poll()
            ref = self.session.read("step", at=event.after).ref
        self.current = tuple(items)
        # Discard abandoned futures on a branch. No second stack of mutable spectra.
        live = {id(item) for item in self.current}
        self.operations = {k: v for k, v in self.operations.items() if id(v[-1]) in live}
        self.operations[ref] = self.current

    def target(self, direction):
        from scientific_core import ProjectRevision

        number = self.session.status()[direction]
        if number is None:
            raise ValueError("No processing step available.")
        # Redo can point back to a nonzero revision of the empty recipe.
        if not number or (direction == "undo" and len(self.current) == 1):
            return ()
        row = self.session.read("step", at=ProjectRevision("recipe", number))
        return self.operations[row.ref]

    def move(self, direction, items):
        with self.lock:
            self._discard()
            getattr(self.session, direction)(uuid4().hex, self.session.current().revision)
            self.events.poll()
        self.current = tuple(items)


def cursor_for(document, key):
    from vibrational_finder.processing_state import SpectrumProcessingState
    profile = document.state.profile_states.get(key)
    return history(document, key, profile.processing if profile else SpectrumProcessingState())


def history(document, key, state):
    histories = document._recipes
    old = histories.get(key)
    if old and (old.revision != state.revision or len(old.current) != len(state.operations)
                or any(x is not y for x, y in zip(old.current, state.operations))):
        histories.pop(key).close()
        old = None
    if old is None:
        old = histories[key] = RecipeHistory(state)
    return old
