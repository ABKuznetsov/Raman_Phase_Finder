"""Typed desktop edits. Core accepts an immutable value before Raman publishes it."""

import json
from uuid import uuid4

from vibrational_finder.plot_view_commands import valid_plot_patch
from .commands import Command
from .plot_controls import PLOT_CONTROLS

VISIBILITY = "raman.spectrum.visibility"
APPEARANCE = "raman.plot.appearance"


def register_edits(app, spectrum_refs, project_id):
    from scientific_core import ObjectId, ObjectRevision, RevisionId, RevisionRef, SchemaRef
    from scientific_core.commands.actions import Action
    from scientific_core.project import ProjectChange
    from scientific_core.schema import SchemaDescriptor

    def visible(keys):
        return (type(keys) is list and all(type(k) is str and k in spectrum_refs for k in keys)
                and len(set(keys)) == len(keys))

    slider = PLOT_CONTROLS.offset
    modes = {key for key, _ in PLOT_CONTROLS.display_modes}
    rules = {
        VISIBILITY: ("Visible spectra", visible),
        Command.DISPLAY_MODE.value: ("Display mode", lambda mode: type(mode) is str and mode in modes),
        Command.DISPLAY_OFFSET.value: ("Stack offset", lambda n: type(n) is int and slider.minimum <= n <= slider.maximum),
        Command.NORMALIZE_DISPLAY.value: ("Display normalization", lambda flag: type(flag) is bool),
        APPEARANCE: ("Plot settings", lambda patch: type(patch) is dict and bool(patch) and valid_plot_patch(patch)),
    }
    schemas = {}
    for key, (title, validate) in rules.items():
        schema = SchemaRef(key, 1)
        app.schemas.register(SchemaDescriptor(schema, title, "json"))
        app.schemas.register_validator(schema, lambda data, check=validate: check(json.loads(data.payload)))

        def prepare(state, parameters, object_id=ObjectId(key)):
            ref = RevisionRef(object_id, RevisionId(uuid4().hex))
            return ProjectChange(state.revision, select=(ref,), revisions=(ObjectRevision(ref, parameters),))

        app.actions.register(Action(key, title, schema), prepare,
                             available=lambda state: state.revision.project_id == project_id)
        app.composition.allow_action(key)
        schemas[key] = schema
    return schemas
