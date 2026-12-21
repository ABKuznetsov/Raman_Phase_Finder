"""One live desktop per open project. No GUI types or scientific arrays."""

from __future__ import annotations

import json
from dataclasses import replace
from uuid import uuid4

from vibrational_finder.core.scientific_core_runtime import require_scientific_core

from .commands import Command
from .composition import build_plan
from .desktop_commands import DesktopRequest, register_requests
from .panels import SplitSpec, TabSpec
from .standard import STANDARD_INTERFACE, DesktopInterfaceSpec
from .workspace_actions import register_edits


class CoreWorkbench:
    def __init__(self, state, spec: DesktopInterfaceSpec = STANDARD_INTERFACE):
        require_scientific_core()
        from scientific_core.sdk import Application

        self.app = Application()
        try:
            self._refs = {}
            self._ids = {}
            self.project_id = uuid4().hex
            self._desktop_id = uuid4().hex
            self._edits = register_edits(self.app, self._refs, self.project_id)
            self._requests = register_requests(self.app, self._desktop_id, spec, self._edits)
            self.plan = build_plan(self.app, spec, {**self._edits, **self._requests})
            self._nodes = {n.instance_id: n for n in self.plan.walk()}
            self.plot_node = self._nodes["plot"]
            self._splits = {"workspace": spec.main_split, "spectra": spec.center_split}
            self.tabs = tuple(TabSpec(n.instance_id, dict(n.properties)["label"])
                              for n in self._nodes["analysis"].children)
            menus = {f"menu.{m.id}": m for m in spec.menus}
            self.menus = tuple(menus[n.instance_id] for n in self._nodes["menus"].children)
            self.interface = replace(spec, menus=self.menus, right_tabs=self.tabs,
                                     main_split=self.split("workspace"), center_split=self.split("spectra"))
            self.app.store.create(self._desktop_id)
            self.app.store.create(self.project_id)
            self.interaction = self.app.interaction(self.project_id, plan=self.plan, context="selection")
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
            self.app.commands.apply(uuid4().hex, ProjectChange(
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
        from scientific_core import Snapshot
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
        accepted = self.app.actions.invoke(key, uuid4().hex, revision, params)
        ref, = accepted.refs
        action, argument = json.loads(self.app.store.revisions.get(ref).snapshot.payload)
        return DesktopRequest(source, Command(action), argument)

    def edit(self, command, value, *, expected=None):
        from scientific_core import ObjectId, Snapshot

        key = str(command)
        snapshot = Snapshot(self._edits[key], json.dumps(value, allow_nan=False).encode())
        revision = self.interaction.current.revision if expected is None else expected
        self.app.actions.invoke(key, uuid4().hex, revision, snapshot)
        ref = self.app.store.selected(self.project_id, ObjectId(key))
        return json.loads(self.app.store.revisions.get(ref).snapshot.payload)

    def close(self) -> None:
        self.app.close()
