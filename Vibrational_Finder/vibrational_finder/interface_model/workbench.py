"""A Core document session and a separate transient desktop, independent of GUI toolkits."""

from __future__ import annotations

import json
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from weakref import finalize

from vibrational_finder.core.cache import app_cache_dir
from vibrational_finder.core.task_runtime import resource_host
from dataclasses import replace
from uuid import uuid4

from vibrational_finder.core.scientific_core_runtime import require_scientific_core

from .commands import Command
from .composition import build_plan
from .desktop_commands import DesktopRequest, REQUEST_ID, register_requests
from .panels import SplitSpec
from .standard import STANDARD_INTERFACE, DesktopInterfaceSpec
from .workspace_actions import register_edits


class CoreWorkbench:
    def __init__(self, state, spec: DesktopInterfaceSpec = STANDARD_INTERFACE):
        require_scientific_core()
        from scientific_core.sdk import Application

        contexts = ExitStack()
        self.close = finalize(self, contexts.close)
        self.app = contexts.enter_context(Application(history_host=resource_host()))
        try:
            self._refs = {}
            self._ids = {}
            self.project_id = uuid4().hex
            self._desktop_id = uuid4().hex
            self.app.store.create(self._desktop_id)
            self.app.store.create(self.project_id)
            root = contexts.enter_context(TemporaryDirectory(dir=app_cache_dir(), prefix="workspace-"))
            journal = contexts.enter_context(self.app.create_journal(Path(root) / "journal"))
            self.session = contexts.enter_context(journal.project(self.project_id))
            self.desktop = contexts.enter_context(journal.project(self._desktop_id))
            from vibrational_finder.core.document_history import DocumentHistory
            self.history = DocumentHistory(self.session, state, Path(root), contexts, self.app.store.revisions)
            self._events = self.session.subscribe()
            self._edits = register_edits(self.app, self._refs, self.project_id, self.history.prepare_edit)
            self._requests = register_requests(self.app, self._desktop_id, spec, self._edits)
            self.plan = build_plan(self.app, spec, {**self._edits, **self._requests})
            self._nodes = {n.instance_id: n for n in self.plan.walk()}
            self.plot_node = self._nodes["plot"]
            self._splits = {"workspace": spec.main_split, "spectra": spec.center_split}
            tabs = {tab.id: tab for tab in spec.right_tabs}
            self.tabs = tuple(tabs[n.instance_id] for n in self._nodes["analysis"].children)
            menus = {f"menu.{m.id}": m for m in spec.menus}
            self.menus = tuple(menus[n.instance_id] for n in self._nodes["menus"].children)
            self.interface = replace(spec, menus=self.menus, right_tabs=self.tabs,
                                     main_split=self.split("workspace"), center_split=self.split("spectra"))
            self.interaction = self.app.interaction(self._desktop_id, plan=self.plan, context="selection")
            self._views = {key: self.interaction.open_view(key) for key, node in self._nodes.items()
                           if any(b.context == "selection" for b in node.bindings)}
            self.sync_spectra(state)
        except BaseException:
            self.close()
            raise

    def split(self, key: str) -> SplitSpec:
        node = self._nodes[key]
        return SplitSpec(tuple(n.instance_id for n in node.children), self._splits[key].stretch,
                         dict(node.properties)["sizes"])

    def sync_spectra(self, state) -> None:
        """Register identities in one delta per import; arbitrary RPFF IDs are payload, not Core keys."""
        from scientific_core import ObjectId, ObjectRevision, RevisionId, RevisionRef, SchemaRef, Snapshot
        from scientific_core.project import ProjectChange

        keys = {item.id for item in state.raman_spectra}
        removed = self._refs.keys() - keys
        added = {}
        for key in keys - self._refs.keys():
            ref = RevisionRef(ObjectId(uuid4().hex), RevisionId("identity"))
            added[key] = ObjectRevision(ref, Snapshot(SchemaRef("raman.selection", 1), json.dumps(key).encode()))
        if removed or added:
            self.desktop.apply(uuid4().hex, ProjectChange(
                self.interaction.current.revision, remove=tuple(self._refs[key].object_id for key in removed),
                revisions=tuple(added.values()), select=tuple(item.ref for item in added.values()),
            ))
            for key in removed:
                del self._ids[self._refs.pop(key)]
            for key, revision in added.items():
                self._refs[key] = revision.ref
                self._ids[revision.ref] = key
        self.focus(state.active_spectrum_key)

    def focus(self, key: str | None) -> str | None:
        view = self._views["project"]
        ref = self._refs.get(key)
        selected = view.select((ref,), revision=view.current.revision) if ref else view.clear()
        return self._ids.get(selected.focus)

    def selected_id(self, view: str) -> str | None:
        return self._ids.get(self._views[view].current.focus)

    @property
    def desktop_revision(self):
        return self.app.store.current(self._desktop_id).revision

    def dispatch(self, source: str, command: Command, value=None, *, expected=None) -> DesktopRequest:
        """Only issue a request bound to this control in the checked composition."""
        from scientific_core import ObjectId, Snapshot
        from scientific_core.project import ProjectConflict

        node = self._nodes.get(source)
        key = Command(command).value
        if (node is None or key not in self._requests
                or not any(b.event == key and b.action == key for b in node.bindings)):
            raise ValueError(f"No desktop binding for {key} at {source}")
        revision = self.desktop_revision
        if expected is not None and expected != revision:
            raise ProjectConflict("Stale desktop request")
        schema = self._requests[key]
        if schema is None and value is not None:
            raise ValueError(f"{key} takes no parameters")
        params = Snapshot(schema, json.dumps(value, allow_nan=False).encode()) if schema else None
        accepted = self.desktop.invoke(key, uuid4().hex, revision, params)
        # The revision also contains the imported spectrum identities.
        receipt = ObjectId(REQUEST_ID)
        ref, = (ref for ref in accepted.refs if ref.object_id == receipt)
        action, argument = json.loads(self.app.store.revisions.get(ref).snapshot.payload)
        if action != key:
            raise ValueError("Mismatched desktop receipt")
        return DesktopRequest(source, Command(action), argument)

    def edit(self, command, value, *, expected=None):
        from scientific_core import Snapshot

        key = str(command)
        snapshot = Snapshot(self._edits[key], json.dumps(value, allow_nan=False).encode())
        revision = self.session.current().revision if expected is None else expected
        return self.history.edit(key, snapshot, revision)

    def changed(self):
        """Drain the project event stream without consuming the desktop request stream."""
        return bool(self._events.poll())

    def history_actions(self):
        for direction, key in (("undo", Command.UNDO_PROJECT), ("redo", Command.REDO_PROJECT)):
            if self.history.available(direction):
                yield key

    def action_catalog(self):
        """Keep project edits separate from requests routed to a desktop control."""
        return {"project": self.session.action_catalog(), "desktop": self.desktop.action_catalog()}
