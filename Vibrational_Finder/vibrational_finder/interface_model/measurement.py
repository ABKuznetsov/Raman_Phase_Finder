"""Fields and edits for the active measurement card."""

from dataclasses import replace

from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.plugin_api.frontend import EDIT_MEASUREMENT, MeasurementField, MeasurementView
from vibrational_finder.plugin_api.ui import ActionAvailability, ActionDescriptor


MEASUREMENT_ACTION = ActionDescriptor(EDIT_MEASUREMENT, "Edit measurement", ActionAvailability(
    requires_project=True, requires_spectrum=True,
))
MEASUREMENT_FIELDS = (
    MeasurementField("orientation", "Orientation"),
    MeasurementField("polarization", "Polarization"),
    MeasurementField("instrument", "Instrument"),
    MeasurementField("acquisition", "Acquisition"),
    MeasurementField("laser_nm", "Laser wavelength (nm)"),
    MeasurementField("notes", "Notes", multiline=True),
)
_FIELD_KEYS = {field.key for field in MEASUREMENT_FIELDS}


def measurement_view(state, spectrum):
    metadata = state.sample_metadata.get(spectrum.id, {})
    return MeasurementView(ArtifactRef("spectrum", spectrum.id), spectrum.name, tuple(
        replace(field, value=str(metadata.get(field.key, ""))) for field in MEASUREMENT_FIELDS
    ))


def edit_measurement(document, spectrum_id, changes):
    if not changes or changes.keys() - _FIELD_KEYS or any(not isinstance(value, str) for value in changes.values()):
        raise ValueError("Invalid measurement field.")
    current = document.state.sample_metadata.get(spectrum_id, {})
    updates = {key: value.strip() for key, value in changes.items() if value.strip() != current.get(key, "")}
    if updates:
        document.state.sample_metadata[spectrum_id] = {**current, **updates}
        document.mark_changed()
    return bool(updates)
