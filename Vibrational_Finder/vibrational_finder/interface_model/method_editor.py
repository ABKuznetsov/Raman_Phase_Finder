"""One catalog and one parser for the approved numeric worker editors."""

from collections import Counter

from vibrational_finder.plugin_api.background import normalize_parameters
from vibrational_finder.plugin_api.frontend import ProcessingMethod


def method_choices(methods):
    labels = [f"{spec.label} ({spec.method.version})" for spec in methods]
    counts = Counter(s.casefold() for s in labels)
    for spec, label in zip(methods, labels, strict=True):
        if counts[label.casefold()] > 1:
            label += f" — {spec.method.plugin_id} / {spec.method.contribution_id}"
        yield label, spec


def available_methods(releases):
    try:
        return tuple(ProcessingMethod(s.method, s.label, s.parameters, s.slot)
                     for s in releases.available() if s.method.digest)
    except (OSError, ValueError, RecursionError):
        return ()


def panel_methods(section, methods):
    return tuple(m for m in methods if section.method_slot and m.slot == section.method_slot)


def match_methods(releases):
    from vibrational_finder.plugin_api.analysis import MATCH_SLOT

    return tuple(method for method in available_methods(releases) if method.slot == MATCH_SLOT)


def editor_parameters(spec, values):
    parsed = {}
    for field in spec.parameters:
        text = values[field.id]
        if field.kind in ("choice", "file", "text"):
            parsed[field.id] = text
            continue
        try:
            parsed[field.id] = int(text) if field.kind == "integer" else float(text.replace(",", "."))
        except (ValueError, OverflowError) as exc:
            raise ValueError(f"{field.label} — {field.minimum} … {field.maximum}") from exc
    return normalize_parameters(spec.parameters, parsed)


def method_parameters(section, method, parameters):
    spec = next((s for s in section.methods if s.method == method and s.slot == section.method_slot), None)
    if spec is None:
        raise ValueError("This processing method is unavailable.")
    return normalize_parameters(spec.parameters, parameters)
