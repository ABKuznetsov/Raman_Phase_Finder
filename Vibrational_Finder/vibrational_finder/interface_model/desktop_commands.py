"""Core-backed desktop requests, separate from the measurement edit history."""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
from uuid import uuid4

from .bands import band_cell
from .commands import Command
from .elements import ELEMENT_SYMBOLS
from .menus import INTERFACE_SCALE_PERCENTAGES


@dataclass(frozen=True, slots=True)
class DesktopRequest:
    source: str
    command: Command
    value: str | int | bool | list | None = None


def _key(value):
    return type(value) is str and bool(value.strip())


def _pair(value):
    return type(value) is list and len(value) == 2


def _item(value, kinds=("spectrum", "series")):
    return _pair(value) and value[0] in kinds and _key(value[1])


def _element(value):
    return type(value) is str and value in ELEMENT_SYMBOLS


REQUEST_ID = "raman.desktop.request"


PLUGIN_MENUS = {
    "file": (Command.PLUGIN_EXPORT,),
    "tools": (Command.PLUGIN_ANALYSIS, Command.CANCEL_PLUGIN_ANALYSIS),
    "plugins": (Command.PLUGIN_TOOL, Command.PLUGIN_WORKSPACE, Command.CLEAR_OVERLAYS),
}


def register_requests(app, target, spec, edits):
    """Prepare a receipt only. Never open dialogs or nest writes inside an SDK action."""
    from .phase_editor import display_fields_valid
    from scientific_core import ObjectId, ObjectRevision, RevisionId, RevisionRef, SchemaRef, Snapshot
    from scientific_core.commands.actions import Action
    from scientific_core.project import ProjectChange
    from scientific_core.schema import SchemaDescriptor

    section_keys = {item.key for item in spec.processing_sections}
    checks = {
        Command.INTERFACE_SCALE: lambda n: type(n) is int and n in INTERFACE_SCALE_PERCENTAGES,
        Command.PLUGIN_TOOL: _key,
        Command.DELETE_BAND: lambda row: type(row) is int and row >= 0,
        Command.EDIT_BAND: band_cell,
        Command.PEAK_SHAPE: lambda v: _pair(v) and all(map(_key, v)),
        Command.SET_PHASE_DISPLAY: lambda v: isinstance(v, dict) and display_fields_valid(v),
        Command.RENAME_ITEM: lambda v: _item(v, ("project", "series", "spectrum")),
        Command.DELETE_ITEM: _item,
        Command.MOVE_TO_SERIES: lambda v: _pair(v) and _key(v[0]) and type(v[1]) is str,
        Command.SET_RESULT_VISIBLE: lambda v: _pair(v) and _key(v[0]) and type(v[1]) is bool,
        Command.EXPORT_REFERENCES: lambda v: (
            _pair(v) and type(v[0]) is list and bool(v[0]) and all(map(_key, v[0]))
            and _key(v[1]) and re.fullmatch(r"\.[a-zA-Z0-9._-]+", v[1]) is not None
        ),
        Command.REQUIRE_ELEMENT: _element,
        Command.EXCLUDE_ELEMENT: _element,
        Command.PAINT_ELEMENTS: lambda v: (
            _pair(v) and type(v[0]) is list and all(map(_element, v[0]))
            and v[1] in ("required", "excluded", "neutral")
        ),
        Command.SEARCH_CURRENT: lambda query: type(query) is str,
        Command.SEARCH_CANDIDATES: lambda query: type(query) is str,
    }
    for key in (Command.MOVE_UP, Command.MOVE_DOWN):
        checks[key] = lambda v: v is None or _item(v)
    for key in (Command.PREVIEW_CANDIDATE, Command.ACCEPT_CANDIDATE, Command.RESULT_COLOR, Command.REMOVE_RESULT):
        checks[key] = _key
    for key in (Command.OPEN_SECTION, Command.CLOSE_SECTION):
        checks[key] = lambda name: type(name) is str and name in section_keys
    for key in (Command.CONTEXT_HELP, Command.FULLSCREEN, Command.EDIT_LAYOUT,
                Command.ALL_OBSERVED_BLACK, Command.CALIBRATE_AXIS, Command.CANDIDATE_PROFILE):
        checks[key] = lambda flag: type(flag) is bool

    labels = {item.command: item.label for menu in spec.menus for item in menu.entries if item.command}
    labels.update({b.command: b.label for b in (
        *spec.toolbar.buttons, *spec.toolbar.attached_buttons, *spec.plot_controls.toggles,
        spec.project_add_series, *spec.project_order_buttons,
    )})
    receipt = SchemaRef(REQUEST_ID, 1)
    app.schemas.register(SchemaDescriptor(receipt, "Accepted desktop command", "json"))
    schemas = {}
    for command in Command:
        key = command.value
        if key in edits:
            continue
        label = labels.get(command, command.name.replace("_", " ").capitalize())
        schema = None
        if command in checks:
            schema = SchemaRef(key, 1)
            app.schemas.register(SchemaDescriptor(schema, label, "json"))
            app.schemas.register_validator(schema, lambda data, check=checks[command]: check(json.loads(data.payload)))

        def prepare(state, params, action=key):
            value = json.loads(params.payload) if params is not None else None
            ref = RevisionRef(ObjectId(REQUEST_ID), RevisionId(uuid4().hex))
            snapshot = Snapshot(receipt, json.dumps([action, value]).encode())
            return ProjectChange(state.revision, select=(ref,), revisions=(ObjectRevision(ref, snapshot),))

        app.actions.register(Action(key, label, schema), prepare,
                             available=lambda state: state.revision.project_id == target)
        app.composition.allow_action(key)
        schemas[key] = schema
    return schemas
