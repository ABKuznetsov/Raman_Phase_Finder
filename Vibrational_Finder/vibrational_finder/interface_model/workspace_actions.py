"""Typed desktop edits. Core accepts an immutable value before Raman publishes it."""

import json

from vibrational_finder.plot_view_commands import valid_plot_patch
from vibrational_finder.plugin_api.frontend import SET_PROJECT_NOTE
from .commands import Command
from .plot_controls import valid_display_value

VISIBILITY = "raman.spectrum.visibility"
APPEARANCE = "raman.plot.appearance"


UI_FIELDS = {
    APPEARANCE: "plot_view_settings",
    Command.NORMALIZE_DISPLAY: "normalization_mode",
    Command.DISPLAY_MODE: "display_mode",
    Command.DISPLAY_OFFSET: "multi_offset",
}


def valid_notes(notes):
    return isinstance(notes, dict) and all(
        isinstance(key, str) and key.partition(":")[0] in {"project", "series", "spectrum"}
        and key.partition(":")[2] and isinstance(note, str) and "\0" not in note
        for key, note in notes.items()
    )


def update_section(key, value, ui):
    if key == SET_PROJECT_NOTE:
        return "tree_notes", value
    if key == VISIBILITY:
        return "visible_observed_keys", value
    field = UI_FIELDS[key]
    if key == APPEARANCE:
        ui[field].update(value)
    elif key == Command.NORMALIZE_DISPLAY:
        ui[field] = "max" if value else "none"
    else:
        ui[field] = value
    return "ui", ui


def register_edits(app, spectrum_refs, project_id, prepare):
    from scientific_core import SchemaRef
    from scientific_core.commands.actions import Action
    from scientific_core.schema import SchemaDescriptor

    def visible(keys):
        return (type(keys) is list and all(type(k) is str and k in spectrum_refs for k in keys)
                and len(set(keys)) == len(keys))

    rules = {
        VISIBILITY: ("Visible spectra", visible),
        SET_PROJECT_NOTE: ("Project notes", valid_notes),
        APPEARANCE: ("Plot settings", lambda patch: type(patch) is dict and bool(patch) and valid_plot_patch(patch)),
    }
    for command, title in (
        (Command.DISPLAY_MODE, "Display mode"),
        (Command.DISPLAY_OFFSET, "Stack offset"),
        (Command.NORMALIZE_DISPLAY, "Display normalization"),
    ):
        rules[command.value] = (title, lambda value, action=command: valid_display_value(action, value))
    schemas = {}
    for key, (title, validate) in rules.items():
        schema = SchemaRef(key, 1)
        app.schemas.register(SchemaDescriptor(schema, title, "json"))
        app.schemas.register_validator(schema, lambda data, check=validate: check(json.loads(data.payload)))

        app.actions.register(Action(key, title, schema), prepare,
                             available=lambda state: state.revision.project_id == project_id)
        app.composition.allow_action(key)
        schemas[key] = schema
    return schemas
