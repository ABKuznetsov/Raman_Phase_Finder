"""Default plot appearance shared by desktops using the same user profile."""

import json

from vibrational_finder.component_store import atomic
from vibrational_finder.core.app_paths import app_data_root
from vibrational_finder.interface_model.plot_appearance import FACTORY_PLOT_APPEARANCE, appearance_form_values
from vibrational_finder.plot_view_commands import valid_plot_patch


def _read_json(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(value, dict):
            return value
    except (OSError, ValueError, RecursionError):
        pass
    return None


def saved_plot_defaults() -> dict | None:
    data = _read_json(app_data_root() / "plot-appearance.json")
    if data is None:
        return None
    return {key: value for key, value in data.items()
            if key in FACTORY_PLOT_APPEARANCE and valid_plot_patch({key: value})}


def default_plot_appearance() -> dict:
    stored = saved_plot_defaults()
    if stored is not None:
        return stored
    legacy = _read_json(app_data_root() / "tk-settings.json") or {}
    return {"grid_visible": True} if legacy.get("grid") is True else {}


def save_plot_defaults(settings) -> None:
    values = appearance_form_values(settings)
    atomic(app_data_root() / "plot-appearance.json", json.dumps(values, ensure_ascii=False).encode("utf-8"))


def new_project_with_plot_defaults():
    from vibrational_finder.project_state import VibrationalProjectState

    state = VibrationalProjectState()
    state.ui.plot_view_settings.update(default_plot_appearance())
    return state
