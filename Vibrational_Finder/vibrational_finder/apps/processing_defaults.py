"""Defaults for opening an editor. Never modify a recipe or run an analysis here."""
from dataclasses import replace
import json

from vibrational_finder.component_store import atomic
from vibrational_finder.core.app_paths import app_data_root
from vibrational_finder.interface_model.processing import PROCESSING_SECTIONS
from vibrational_finder.interface_model.method_editor import available_methods, method_choices, panel_methods


NATIVE = {"smooth": "method", "background": "method", "normalize": "mode", "bands": "direction"}


def read():
    try:
        values = json.loads((app_data_root() / "processing-defaults.json").read_text(encoding="utf-8"))
        if isinstance(values, dict):
            return {k: v for k, v in values.items() if isinstance(v, str)}
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def save(values):
    atomic(app_data_root() / "processing-defaults.json", json.dumps(values).encode())


def _identity(spec):
    method = spec.method
    return json.dumps([method.plugin_id, method.contribution_id, method.version,
                       method.digest, method.contract_version], separators=(",", ":"))


def options():
    from vibrational_finder.plugin_host.background_releases import BackgroundReleases

    methods = available_methods(BackgroundReleases())
    for panel in PROCESSING_SECTIONS:
        if panel.key not in NATIVE:
            continue
        if panel.method_slot:
            providers = tuple((_identity(spec), label) for label, spec in method_choices(panel_methods(panel, methods)))
            yield panel.key + ".provider", panel.title_key, "", (("", "Built-in"), *providers)
        field = next(field for field in panel.fields if field.id == NATIVE[panel.key])
        yield panel.key, panel.title_key, field.default, field.choices


def editor(section):
    if section.key not in NATIVE:
        return section
    value = read().get(section.key)
    if not value:
        return section
    return replace(section, fields=tuple(
        replace(field, default=value) if field.id == NATIVE[section.key] and value in dict(field.choices)
        else field for field in section.fields))


def provider(key, methods):
    """Only select the exact previously chosen release from the currently authorized set."""
    if methods:
        selected = read().get(key + ".provider")
        return next((spec for spec in methods if spec.method.digest and _identity(spec) == selected), None)
    return None
