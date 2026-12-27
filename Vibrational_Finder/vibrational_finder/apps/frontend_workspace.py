"""Project tree and display edits for hosts using the detached frontend API."""
from dataclasses import replace

from vibrational_finder.apps.frontend_references_plot import reference_projection
from vibrational_finder.interface_model.commands import Command
from vibrational_finder.interface_model import phase_editor
from vibrational_finder.interface_model.plot_controls import ASPECT_RATIOS, DISPLAY_COMMANDS
from vibrational_finder.interface_model.workspace_actions import APPEARANCE, VISIBILITY, SET_PROJECT_NOTE
from vibrational_finder.plot_display_commands import apply_plot_display_command, plot_display_settings
from vibrational_finder.plot_legends import LegendSpectrum, build_plot_legends
from vibrational_finder.plot_projection import SPECTRUM_OVERLAY_COLORS, project_spectra_for_display
from vibrational_finder.plot_settings import plot_wavelength_context
from vibrational_finder.plot_view_commands import apply_plot_view_command, plot_appearance_value, plot_aspect_mode
from vibrational_finder.interface_model.plot_appearance import FACTORY_PLOT_APPEARANCE
from vibrational_finder.plugin_api.background import SpectrumView
from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.plugin_api.frontend import DisplayTrace, FrontendSeries, WorkspaceView
from vibrational_finder.plugin_api.ui import ActionDescriptor
from vibrational_finder.project_model import observed_by_id
from vibrational_finder.project_tree_commands import (
    create_series, delete_object, move_spectrum_to_series, rename_object, reorder_object, set_spectrum_visibility, set_project_note,
)

WORKSPACE_ACTIONS = {
    str(action): ActionDescriptor(str(action), title)
    for action, title in (
        (Command.ADD_SERIES, "Add series"), (Command.MOVE_UP, "Up"), (Command.MOVE_DOWN, "Down"),
        (Command.MOVE_TO_SERIES, "Move to series"), (VISIBILITY, "Visible"),
        (SET_PROJECT_NOTE, "Project notes"), (Command.RENAME_ITEM, "Rename"), (Command.DELETE_ITEM, "Delete project item"),
        (Command.DISPLAY_MODE, "One spectrum"), (Command.DISPLAY_OFFSET, "Offset"),
        (Command.NORMALIZE_DISPLAY, "Normalize"), (Command.ALL_OBSERVED_BLACK, "All black"),
        (APPEARANCE, "Plot settings"),
    )
}


def apply_workspace_edit(document, request):
    if document is None or request.selected_paths:
        return False
    action, params, targets = request.action_id, request.parameters, request.targets
    if not targets:
        if action == Command.ADD_SERIES and params.keys() == {"name"}:
            name = params["name"]
            return isinstance(name, str) and bool(name.strip()) and bool(create_series(document, name))
        if action == APPEARANCE:
            if params.keys() == {"value"}:
                value = params["value"]
                return isinstance(value, str) and value in ("Fit", *ASPECT_RATIOS) and apply_plot_view_command(
                    document, {"aspect_mode": value})
            if params.keys() <= FACTORY_PLOT_APPEARANCE.keys() | {"label_offsets"}:
                return apply_plot_view_command(document, params)
            return False
        if params.keys() != {"value"}:
            return False
        value = params["value"]
        if action == Command.ALL_OBSERVED_BLACK:
            return type(value) is bool and apply_plot_view_command(document, {"all_observed_black": value})
        if action in DISPLAY_COMMANDS:
            return apply_plot_display_command(document, Command(action), value)
        return False
    if len(targets) != 1 or not isinstance(targets[0], ArtifactRef):
        return False
    target = targets[0]
    if not isinstance(target.kind, str) or not isinstance(target.id, str):
        return False
    if action == SET_PROJECT_NOTE:
        return params.keys() == {"text"} and set_project_note(document, target, params["text"])
    if action == Command.RENAME_ITEM:
        return (params.keys() == {"name"} and isinstance(params["name"], str)
                and rename_object(document, target.kind, target.id, params["name"]))
    if action == Command.DELETE_ITEM:
        return not params and delete_object(document, target.kind, target.id)
    if action in (Command.MOVE_UP, Command.MOVE_DOWN) and not params:
        return reorder_object(document, target.kind, target.id, -1 if action == Command.MOVE_UP else 1)
    if action == VISIBILITY and params.keys() == {"visible"} and type(params["visible"]) is bool:
        return set_spectrum_visibility(document, target.kind, target.id, params["visible"])
    if action == Command.MOVE_TO_SERIES and target.kind == "spectrum" and params.keys() == {"series"}:
        return isinstance(params["series"], str) and move_spectrum_to_series(document, target.id, params["series"] or None)
    return False


def workspace_view(document, active, original, *, spectra=None, reveal_active=False):
    state = document.state
    settings = plot_display_settings(state.ui)
    appearance = state.ui.plot_view_settings
    checked = frozenset(state.visible_observed_keys)
    series = tuple(FrontendSeries(s.id, s.name, tuple(s.spectrum_ids)) for s in state.series)
    primary, others = project_spectra_for_display(state, active, ordered=spectra, reveal_active=reveal_active)
    traces = []
    if primary is not None:
        for trace, offset in ((primary, 0.), *others):
            try:
                data = original if trace is active else SpectrumView(tuple(trace.x), tuple(trace.y), trace.x_unit, trace.y_unit)
            except ValueError:
                continue
            if data is not None:
                traces.append(DisplayTrace(trace.id, trace.name, data, offset))
    return WorkspaceView(series, checked, tuple(traces), settings.mode, settings.normalized, settings.offset_percent,
                         bool(appearance.get("all_observed_black")), plot_aspect_mode(appearance),
                         {key: appearance[key] for key in FACTORY_PLOT_APPEARANCE if key in appearance},
                         plot_wavelength_context((primary, *(trace for trace, _ in others)) if primary else (),
                                                 state.sample_metadata),
                         primary.kind if primary is not None else "raman")


def workspace_legends(state, workspace, active, active_entries, independent_entries, *, fitted=False,
                      show_experiment=True):
    """Project legends for the actual display stack, including its non-active references."""
    settings = state.ui.plot_view_settings
    active_id = active.id if active is not None else None
    visible = plot_appearance_value(settings, "layer_observed_visible")
    spectra = observed_by_id(state)
    entries = {}
    inputs = []
    traces = []
    for index, trace in enumerate(workspace.traces):
        if fitted and index:
            break
        if trace.id == active_id:
            entries[trace.id] = active_entries
        else:
            layers, entries[trace.id] = _secondary_phase_plot(
                state, spectra[trace.id], trace, settings, normalized=workspace.normalized,
            )
            if layers:
                trace = replace(trace, reference_layers=layers)
        color = (SPECTRUM_OVERLAY_COLORS[(index - 1) % len(SPECTRUM_OVERLAY_COLORS)] if index else
                 plot_appearance_value(settings, "observed_color") or "#d81b60")
        observed_visible = visible and (show_experiment or trace.id != active_id)
        if not observed_visible:
            color = plot_appearance_value(settings, "legend_color")
        elif workspace.black:
            color = "#000000"
        inputs.append(LegendSpectrum(trace.id, trace.name, color, observed_visible))
        traces.append(trace)
    return replace(workspace, traces=tuple(traces)), build_plot_legends(
        inputs, entries, settings, multi=workspace.stacked and not fitted, independent_entries=independent_entries,
    )


def _secondary_phase_plot(state, raw, trace, settings, *, normalized):
    profile = state.profile_states.get(trace.id)
    if profile is not None and profile.selected_results:
        projected = replace(raw, x=trace.spectrum.x, y=trace.spectrum.y)
        return reference_projection(
            projected, profile.selected_results, profile.visible_selected_candidate_keys,
            state.candidate_colors, settings, observed_bands=state.sample_bands.get(trace.id, ()), offset=trace.offset,
        )
    stored = phase_editor.stored_subtraction(state, trace.id)
    if stored is None:
        return (), ()
    from vibrational_finder.apps.frontend_phases import plot_projection

    projected = replace(raw, x=trace.spectrum.x, y=trace.spectrum.y)
    editor = phase_editor.editor_view(state, trace.id, stored=stored)
    low, scale = 0., 1.
    if normalized:
        low = min(raw.y)
        scale = 1. / (max(raw.y) - low or 1.)
    return plot_projection(projected, profile, state.candidate_colors, editor, settings, stored=stored,
                           offset=trace.offset, normalization=(low, scale))
