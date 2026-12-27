"""Backend-neutral commands and projection for the project's plot appearance."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from copy import deepcopy
from dataclasses import asdict
from math import isfinite
from typing import TYPE_CHECKING

from vibrational_finder.interface_model.plot_controls import ASPECT_RATIOS, PHASE_DISPLAY, PLOT_CONTROLS, trace_setting
from vibrational_finder.plot_settings import PlotViewSettings, finder_plot_defaults

if TYPE_CHECKING:
    from vibrational_finder.project_document import ProjectDocument


LAYER_FIELDS = {
    "layer_reference_bottom_ticks_visible": "layer_reference_shift_ticks_visible",
    "layer_coverage_markers_visible": "layer_reference_peak_markers_visible",
}

_VIEW_DEFAULTS = asdict(finder_plot_defaults())
_PROJECT_DEFAULTS = {
    LAYER_FIELDS.get(key, key): value for key, value in _VIEW_DEFAULTS.items() if key != "aspect_ratio"
} | {
    "aspect_mode": "Fit",
    "all_observed_black": False,
    **{trace_setting(key): default for _, key, default in PHASE_DISPLAY.traces},
    "phase_peak_shapes": {},
    "subtraction_phase_layers": {},
    "single_legend_positions": {},
    "multi_legend_positions": {},
    "reference_legend_position": None,
    "mode_legend_position": None,
    "multi_common_legend_position": None,
}
_PHASE_LAYER_DEFAULTS = {key: value for _, key, value in PLOT_CONTROLS.subtraction_layers}


def plot_aspect_mode(settings: Mapping[str, object]) -> str:
    mode = settings.get("aspect_mode")
    return mode if isinstance(mode, str) and (mode in ASPECT_RATIOS or mode == "Custom") else "Fit"


def multi_legend_mode(settings: Mapping[str, object]) -> str:
    mode = settings.get("multi_phase_legend_mode")
    return str(mode) if any(mode == code for code, _ in PLOT_CONTROLS.phase_legend_modes) else "common"


def _finite_number(value: object) -> bool:
    if type(value) not in {int, float}:
        return False
    try:
        return isfinite(value)
    except OverflowError:
        return False


def _position(value: object) -> bool:
    return isinstance(value, list) and len(value) == 2 and all(_finite_number(item) for item in value)


def _compatible(value: object, default: object) -> bool:
    if type(default) in {int, float}:
        return _finite_number(value)
    if default is None:
        return _position(value)
    return type(value) is type(default)


def plot_appearance_value(stored: Mapping[str, object], key: str):
    if key == "aspect_mode":
        return plot_aspect_mode(stored)
    if key == "multi_phase_legend_mode":
        return multi_legend_mode(stored)
    default = _PROJECT_DEFAULTS[key]
    value = stored.get(key, default)
    return value if _valid_change(key, value) else default


def resolve_plot_view_settings(stored: Mapping[str, object]) -> PlotViewSettings:
    values = {key: plot_appearance_value(stored, LAYER_FIELDS.get(key, key)) for key in _VIEW_DEFAULTS
              if key != "aspect_ratio"}
    mode = plot_aspect_mode(stored)
    ratio = ASPECT_RATIOS.get(mode)
    if mode == "Custom":
        width = values["custom_aspect_width"]
        height = values["custom_aspect_height"]
        ratio = (width if width > 0 else 4.0) / (height if height > 0 else 2.0)
        ratio = min(100.0, max(0.01, ratio))
    values["aspect_ratio"] = ratio
    values["multi_phase_legend_mode"] = multi_legend_mode(stored)
    return PlotViewSettings(**values)


def reference_plot_options(stored: Mapping[str, object]) -> dict[str, bool]:
    return {option: plot_appearance_value(stored, key) for option, key in (
        ("show_profiles", "layer_phase_profiles_visible"),
        ("show_bands", "layer_phase_ticks_visible"),
        ("show_peak_markers", "layer_reference_peak_markers_visible"),
        ("show_reference_ticks", "layer_reference_shift_ticks_visible"),
        ("show_positions", "layer_peak_labels_visible"),
        ("show_mode_labels", "layer_reference_mode_labels_visible"),
        ("show_assignment_labels", "layer_reference_assignment_labels_visible"),
    )}


def valid_plot_patch(changes: Mapping[str, object]) -> bool:
    for key, value in changes.items():
        if key not in _PROJECT_DEFAULTS or not _valid_change(key, value):
            return False
        if key == "aspect_mode" and plot_aspect_mode(changes) != value:
            return False
        if key == "multi_phase_legend_mode" and multi_legend_mode(changes) != value:
            return False
    return True


def apply_plot_view_command(document: ProjectDocument, changes: Mapping[str, object]) -> bool:
    """Apply one appearance patch, retaining unrelated and legacy project keys."""
    if not valid_plot_patch(changes):
        return False
    stored = document.state.ui.plot_view_settings
    updates = {}
    for key, value in changes.items():
        default = _PROJECT_DEFAULTS[key]
        previous = stored.get(key, default)
        if previous != value or type(value) is bool and type(previous) is not bool:
            updates[key] = deepcopy(value)
    if not updates:
        return False
    from vibrational_finder.interface_model.workspace_actions import APPEARANCE

    document.workspace_edit(APPEARANCE, updates)
    return True


def _valid_change(key: str, value: object) -> bool:
    default = _PROJECT_DEFAULTS[key]
    if not _compatible(value, default) or type(default) is int and type(value) is not int:
        return False
    if key in {"top_axis_scale", "bottom_axis_scale"}:
        return value in {"nm", "wavenumber"}
    if key == "label_density":
        return value in ("auto", "all", "pinned")
    if key == "label_offsets":
        return all(isinstance(k, str) and _position(p) for k, p in value.items())
    if key == "marker_shape":
        return value in {"Circle", "Triangle", "Diamond", "Square"}
    if key == "grid_alpha":
        return 0. <= value <= 1.
    if type(default) in {int, float}:
        limits = {
            "custom_aspect_width": (0.01, 1000.), "custom_aspect_height": (0.01, 1000.),
            "axis_width": (0.1, 20.), "grid_width": (0.1, 20.),
            "observed_width": (0.1, 20.), "calculated_width": (0.1, 20.),
            "tick_length": (0, 48), "plot_border_width": (0, 20), "marker_size": (1, 64),
        }
        if key.endswith("_font_size"):
            return 1 <= value <= 72
        if key.endswith("_tick_spacing"):
            return 0. <= value <= 1.e9
        if key in limits:
            low, high = limits[key]
            return low <= value <= high
    if key in {"single_legend_positions", "multi_legend_positions"}:
        return isinstance(value, dict) and all(isinstance(owner, str) and _position(pos) for owner, pos in value.items())
    if key == "phase_peak_shapes":
        return all(isinstance(spectrum_id, str) and isinstance(shape, list) and len(shape) == 2
                   and all(isinstance(value, str) and value for value in shape) for spectrum_id, shape in value.items())
    if key == "subtraction_phase_layers":
        return isinstance(value, dict) and all(
            isinstance(phase, str) and isinstance(options, dict) and all(
                field not in _PHASE_LAYER_DEFAULTS or isinstance(enabled, bool) for field, enabled in options.items()
            )
            for phase, options in value.items()
        )
    return True


def set_subtraction_phase_layers(
    document: ProjectDocument, phase_keys: Iterable[str], field: str, visible: bool,
) -> bool:
    if field not in _PHASE_LAYER_DEFAULTS or not isinstance(visible, bool):
        return False
    stored = document.state.ui.plot_view_settings.get("subtraction_phase_layers", {})
    layers = dict(stored) if isinstance(stored, dict) else {}
    for key in phase_keys:
        options = layers.get(key, {})
        options = dict(options) if isinstance(options, dict) else {}
        if options.get(field, _PHASE_LAYER_DEFAULTS[field]) != visible:
            options[field] = visible
        if visible and field != "visible" and not options.get("visible", True):
            options["visible"] = True
        if options:
            layers[key] = options
    return apply_plot_view_command(document, {"subtraction_phase_layers": layers})
