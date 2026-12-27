"""Shared source-management labels and the editable REST mapping fields."""

import re

from vibrational_finder.interface_model.language import tr
from vibrational_finder.plugin_api.frontend import (
    CANCEL_SOURCE_OPERATION, CONNECT_SOURCE, DISCONNECT_SOURCE, LIST_SOURCE_SETTINGS, MAINTAIN_SOURCE, SET_SOURCE_ENABLED,
)
from vibrational_finder.plugin_api.ui import ActionDescriptor


SOURCE_ACTIONS = {key: ActionDescriptor(key, label) for key, label in (
    (LIST_SOURCE_SETTINGS, "Manage databases"),
    (CONNECT_SOURCE, "Connect source"),
    (SET_SOURCE_ENABLED, "Use in search"),
    (DISCONNECT_SOURCE, "Disconnect…"),
    (MAINTAIN_SOURCE, "Reference source maintenance"),
    (CANCEL_SOURCE_OPERATION, "Cancel source operation"),
)}

CONNECTION_TYPES = (
    ("csv", "CSV library…"),
    ("folder", "Folder…"),
    ("json", "JSON URL…"),
    ("rest", "REST API…"),
)


def source_visible(category, group):
    return category != "plugin" if group == "main" else category == group


def source_name(name: str) -> str:
    """Translate host captions without changing source IDs or user-supplied names."""
    if name in ("User Library", "Project references"):
        return tr(name)
    prefix, sep, title = name.partition(": ")
    if sep and prefix in ("User", "Folder"):
        return tr(prefix) + sep + title
    return name


def package_label(package) -> str:
    return tr(package.label) + (tr(" (cached)") if package.cached else "")


def source_detail(name: str, detail: str) -> str:
    """Localize the built-in adapters' status rows at display time only."""
    if name == "Oulu CRD":
        return tr("Calculated Raman lines") + " · CC BY 4.0"
    if name == "OpenSpecy":
        count = re.match(r"([0-9,]+) line-indexed", detail)
        return ("OpenSpecy · OSF 8f3sg" + (" · " + tr("Indexed") + " " + count[1] if count else ""))
    if name == "WURM":
        return tr("Calculated mineral modes") + " · CC BY-NC-SA 3.0"
    if name == "ROD":
        match = re.fullmatch(r"(\d+) experimental, (\d+) theoretical Raman; (\d+) line-indexed; CC0", detail)
        if match:
            return tr("{exp} experimental, {calc} theoretical Raman; {indexed} line-indexed; CC0").format(
                exp=match[1], calc=match[2], indexed=match[3])
    if name == "RRUFF":
        match = re.fullmatch(r"(\d+) Raman cards; (.+)", detail)
        if match:
            archives = match[2]
            if archives == "no archives cached":
                archives = tr(archives)
            else:
                def archive_label(key):
                    label = "Raman " + key.replace("_", " ")
                    translated = tr(label)
                    return key if translated == label else translated
                archives = ", ".join(archive_label(key) for key in archives.split(", "))
            return tr("{n} Raman cards; {archives}").format(n=match[1], archives=archives)
    suffix = "Update downloaded; build to switch version"
    if detail.endswith(" · " + suffix):
        return detail[:-len(suffix)] + tr(suffix)
    return tr(detail)


def overview_details(row, *, inspect=True) -> str:
    kinds = {"raman": "Raman", "ftir": "FTIR", "unknown": tr("Unknown")}
    kind = ", ".join(kinds.get(item.value, item.value) for item in row.kinds)
    detail = source_detail(row.name, row.detail)
    count = ""
    if inspect and row.state not in ("failed", "not checked"):
        count = tr("{n} reference" if row.count == 1 else "{n} references").format(n=row.count)
    return " · ".join(part for part in (detail, kind, count) if part)


def mapping_cells(row):
    """Never translate JSON paths, identifiers, formulas or names from the user's data."""
    labels = {"ok": "Found", "error": "Error", "unchecked": "Not checked", "optional": "Optional"}
    detail = row.detail
    if row.level != "ok" or row.field not in ("ID", "Name", "Formula", "Type"):
        if match := re.fullmatch(r"([\d,]+) (points|records found)\.", detail):
            detail = tr("{n} points." if match[2] == "points" else "{n} records found.").format(n=match[1])
        else:
            detail = tr(detail)
    path = tr(row.path) if row.path in ("(root)", "(fixed)") else row.path
    return (str(row.record) if row.record is not None else tr("Response"), tr(row.field),
            path, tr(labels[row.level]), detail)


REST_FIELDS = (
    ("url", "HTTPS endpoint", "https://example.org/api/spectra?limit=100"),
    ("title", "Library name", "Optional"),
    ("license", "Data license", "Optional"),
    ("records_path", "Records array", "Blank if the whole JSON response is an array"),
    ("next_path", "Next-page URL", "Optional, e.g. links.next"),
    ("id_path", "ID", "id"),
    ("name_path", "Name", "material.name"),
    ("formula_path", "Formula", "Optional"),
    ("kind_path", "Spectrum type field", "Optional; otherwise use the fixed type below"),
    ("profile_path", "Profile URL field", "Optional; otherwise use x/y from the record"),
    ("x_path", "X, in cm⁻¹", "spectrum.wavenumbers"),
    ("y_path", "Intensity", "spectrum.intensities"),
)
