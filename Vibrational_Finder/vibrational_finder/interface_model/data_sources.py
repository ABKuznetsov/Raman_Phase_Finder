"""Shared source-management labels and the editable REST mapping fields."""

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
