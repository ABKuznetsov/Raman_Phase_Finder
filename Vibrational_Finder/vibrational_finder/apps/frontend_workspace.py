"""Project tree and display edits for hosts using the detached frontend API."""
from vibrational_finder.interface_model.commands import Command
from vibrational_finder.interface_model.plot_controls import ASPECT_RATIOS
from vibrational_finder.interface_model.workspace_actions import APPEARANCE, VISIBILITY
from vibrational_finder.plot_display_commands import apply_plot_display_command, plot_display_settings
from vibrational_finder.plot_projection import display_spectrum, stack_spectra
from vibrational_finder.plot_view_commands import apply_plot_view_command, plot_aspect_mode
from vibrational_finder.plugin_api.background import SpectrumView
from vibrational_finder.plugin_api.frontend import DisplayTrace, FrontendSeries, WorkspaceView
from vibrational_finder.plugin_api.ui import ActionDescriptor
from vibrational_finder.project_model import observed_spectra
from vibrational_finder.project_tree_commands import (
    create_series, move_spectrum_to_series, reorder_object, set_spectrum_visibility,
)

WORKSPACE_ACTIONS = {
    str(action): ActionDescriptor(str(action), title)
    for action, title in (
        (Command.ADD_SERIES, "Add series"), (Command.MOVE_UP, "Up"), (Command.MOVE_DOWN, "Down"),
        (Command.MOVE_TO_SERIES, "Move to series"), (VISIBILITY, "Visible"),
        (Command.DISPLAY_MODE, "One spectrum"), (Command.DISPLAY_OFFSET, "Offset"),
        (Command.NORMALIZE_DISPLAY, "Normalize"), (Command.ALL_OBSERVED_BLACK, "All black"),
        (APPEARANCE, "Plot aspect ratio"),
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
        if params.keys() != {"value"}:
            return False
        value = params["value"]
        if action == APPEARANCE:
            if not isinstance(value, str) or value not in ("Fit", *ASPECT_RATIOS):
                return False
            return apply_plot_view_command(document, {"aspect_mode": value})
        if action == Command.ALL_OBSERVED_BLACK:
            return type(value) is bool and apply_plot_view_command(document, {"all_observed_black": value})
        if action in (Command.DISPLAY_MODE, Command.DISPLAY_OFFSET, Command.NORMALIZE_DISPLAY):
            return apply_plot_display_command(document, Command(action), value)
        return False
    if len(targets) != 1:
        return False
    target = targets[0]
    if action in (Command.MOVE_UP, Command.MOVE_DOWN) and not params:
        return reorder_object(document, target.kind, target.id, -1 if action == Command.MOVE_UP else 1)
    if action == VISIBILITY and params.keys() == {"visible"} and type(params["visible"]) is bool:
        return set_spectrum_visibility(document, target.kind, target.id, params["visible"])
    if action == Command.MOVE_TO_SERIES and target.kind == "spectrum" and params.keys() == {"series"}:
        return isinstance(params["series"], str) and move_spectrum_to_series(document, target.id, params["series"] or None)
    return False


def workspace_view(document, active, original):
    state = document.state
    settings = plot_display_settings(state.ui)
    appearance = state.ui.plot_view_settings
    checked = frozenset(state.visible_observed_keys)
    series = tuple(FrontendSeries(s.id, s.name, tuple(s.spectrum_ids)) for s in state.series)
    if settings.stacked:
        primary, others = stack_spectra(observed_spectra(state), active, checked,
                                        normalized=settings.normalized, offset_percent=settings.offset_percent)
    else:
        primary, others = display_spectrum(active, normalized=settings.normalized), ()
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
                         bool(appearance.get("all_observed_black")), plot_aspect_mode(appearance))
