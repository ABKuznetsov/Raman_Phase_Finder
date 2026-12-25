"""Shared editable fields and lossless draft operations for Raman reference cards."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from math import isfinite
from pathlib import Path

from vibrational_finder.plugin_api.data import ReferenceEditSnapshot
from vibrational_finder.raman_product import is_infrared_card
from vibrational_finder.services.reference_card_io import (
    CARD_FORMAT, CARD_VERSION, decode_reference_json, reference_profiles, validate_reference_card,
)


@dataclass(frozen=True, slots=True)
class Field:
    key: str
    label: str
    kind: str = "text"
    choices: tuple[tuple[str, str], ...] = ()


CONDITIONS = (
    Field("laser_nm", "Laser wavelength, nm", "positive"),
    Field("temperature_K", "Temperature, K", "nonnegative"),
    Field("laser_power_mW", "Laser power, mW", "nonnegative"),
    Field("integration_time_s", "Integration time, s", "nonnegative"),
    Field("pressure", "Pressure"), Field("sample_form", "Sample form"),
    Field("orientation", "Orientation"), Field("polarization", "Polarization"),
    Field("instrument", "Instrument"), Field("resolution", "Resolution"),
    Field("acquisition_mode", "Acquisition mode / geometry"), Field("operator", "Operator / author"),
    Field("laboratory", "Laboratory"), Field("measurement_date", "Measurement date"),
)

SOURCE_TYPES = (
    ("unknown", "Unknown source"), ("literature", "Literature"), ("database", "Database"),
    ("measurement", "Own measurement"), ("calculation", "Calculation"),
)

LINKS = Field("source_ids", "Linked sources", "sources")
CARD = (
    Field("name", "Compound / reference name"), Field("formula", "Formula"),
    Field("alternative_name", "Alternative name"), Field("origin", "Reference type"),
    Field("citation", "Citation", "multiline"), Field("doi", "DOI"),
    Field("notes", "Notes", "multiline"), LINKS, *CONDITIONS,
)
PROFILE = (
    Field("x_unit", "Profile x unit"), Field("y_unit", "Profile y unit"),
    Field("state", "Profile state", "choice", (("", "Not stated"), ("raw", "Original"), ("processed", "Processed"))),
    LINKS, *(Field("conditions." + f.key, f.label, f.kind) for f in CONDITIONS),
)
BAND = (
    Field("position_cm1", "Raman shift, cm⁻¹", "required number"),
    Field("intensity", "Intensity", "number"), Field("intensity_label", "Relative intensity label"),
    Field("fwhm_cm1", "FWHM", "nonnegative"), Field("uncertainty_cm1", "Uncertainty, cm⁻¹", "nonnegative"),
    Field("mode", "Vibration mode"), Field("symmetry", "Symmetry"), Field("assignment", "Assignment"),
    Field("polarization", "Polarization"), Field("orientation", "Orientation"),
    Field("confidence", "Confidence"), Field("confidence_value", "Numeric confidence", "number"),
    Field("comment", "Source / comment", "multiline"), Field("profile_id", "Linked profile", "profile"), LINKS,
)
SOURCE = (
    Field("type", "Source type", "choice", SOURCE_TYPES), Field("citation", "Citation", "multiline"),
    Field("doi", "DOI"), Field("url", "Source URL"), Field("database", "Source database"),
    Field("record_id", "Source record ID"), Field("laboratory", "Laboratory"),
)

FORMS = {"card": CARD, "profiles": PROFILE, "bands": BAND, "sources": SOURCE}
TABS = (
    ("profiles", "Profiles", ("Profile ID", "Points", "Profile x unit", "Profile y unit", "Linked sources")),
    ("bands", "Bands", ("Shift, cm⁻¹", "Intensity", "FWHM", "Vibration mode", "Symmetry", "Assignment", "Profiles", "Sources")),
    ("sources", "Sources", ("Source ID", "Source type", "Citation", "Source database", "DOI")),
)
COLLECTION_ACTIONS = {
    "profiles": (("attach", "Add spectrum…"), ("edit", "Edit…"), ("replace", "Replace spectrum…"), ("remove", "Remove")),
    "bands": (("add", "Add band…"), ("edit", "Edit…"), ("remove", "Remove")),
    "sources": (("add", "Add source…"), ("edit", "Edit…"), ("remove", "Remove")),
}


def spectrum_file_pattern():
    from vibrational_finder.io.xy_loader import supported_spectrum_extensions

    return " ".join(f"*{extension}" for extension in supported_spectrum_extensions())


def selected_source_ids(original, selected):
    return tuple(key for key in original if key in selected) + tuple(key for key in selected if key not in original)


def _new_id(rows, prefix):
    taken = {item.get("id") for item in rows}
    number = 1
    while f"{prefix}-{number}" in taken:
        number += 1
    return f"{prefix}-{number}"


def _field_value(doc, field):
    key = field.key
    if key.startswith("conditions."):
        return (doc.get("conditions") or {}).get(key.removeprefix("conditions."))
    return doc.get(key)


def _entry_text(field, value):
    if field.kind == "sources":
        return tuple(value or ())
    return "" if value is None else str(value)


def _parse(field, value):
    if field.kind == "sources":
        return list(value) if value else None
    text = value.strip()
    numeric = field.kind in {"number", "required number", "positive", "nonnegative"}
    if not text and field.kind != "required number":
        return None
    if not numeric:
        return text
    try:
        number = float(text.replace(",", "."))
    except ValueError:
        raise ValueError(f"{field.label}: enter a finite number.") from None
    if (not isfinite(number) or (field.kind == "positive" and number <= 0)
            or (field.kind == "nonnegative" and number < 0)):
        raise ValueError(f"{field.label}: enter a valid finite number.")
    return number


class ReferenceCardDraft:
    """One local draft with stable profile/source IDs and explicit associations."""

    def __init__(self, snapshot: ReferenceEditSnapshot | None = None, *, payload: dict | None = None):
        self.target = snapshot.target if snapshot else None
        document = (decode_reference_json(snapshot.document_json.encode("utf-8")) if snapshot else payload)
        if document is not None and is_infrared_card(document):
            raise ValueError("This reference card is infrared; this application supports Raman only.")
        self._legacy = deepcopy(document) if document is not None and document.get("version", 1) == 1 else None
        self._data = deepcopy(document) if document is not None else {}
        self._data.update(format=CARD_FORMAT, version=CARD_VERSION, kind="raman")
        self._data["metadata"] = self._data.get("metadata") or {}
        self._data["profiles"] = reference_profiles(self._data)
        self._data.pop("profile", None)
        self._data["bands"] = [item for item in self._data.get("bands") or [] if item.get("position_cm1") not in (None, "")]
        for field in ("sources", "source_ids"):
            self._data[field] = self._data.get(field) or []
        self._initial_profile = None
        if self._legacy and self._data["profiles"]:
            profile = self._data["profiles"][0]
            profile.setdefault("id", "measurement-1")
            profile["x_unit"] = profile.get("x_unit") or "cm-1"
            profile["y_unit"] = profile.get("y_unit") or "a.u."
            self._initial_profile = deepcopy(profile)

    def rows(self, section):
        if section == "profiles":
            return tuple((p["id"], len(p.get("x") or []), p.get("x_unit"), p.get("y_unit"),
                          ", ".join(p.get("source_ids") or ())) for p in self._data[section])
        if section == "bands":
            return tuple((b.get("position_cm1"), b.get("intensity") if b.get("intensity") not in (None, "")
                          else b.get("intensity_label"), b.get("fwhm_cm1"), b.get("mode"), b.get("symmetry"),
                          b.get("assignment"), b.get("profile_id"),
                          ", ".join(b.get("source_ids") or ())) for b in self._data[section])
        return tuple((s["id"], dict(SOURCE_TYPES).get(s.get("type"), s.get("type")),
                      s.get("citation"), s.get("database"), s.get("doi")) for s in self._data["sources"])

    def options(self, field):
        if field.kind == "sources":
            return tuple((s["id"], " · ".join(str(value) for value in (s["id"], s.get("citation") or s.get("database")) if value))
                         for s in self._data["sources"])
        if field.kind == "profile":
            return (("", "Not stated"), *((p["id"], p["id"]) for p in self._data["profiles"]))
        return field.choices

    def _record(self, section, index):
        if section == "card":
            return {**self._data["metadata"], "source_ids": self._data["source_ids"]}
        if index is not None:
            return self._data[section][index]
        return {"type": "unknown"} if section == "sources" else {}

    def values(self, section, index=None):
        record = self._record(section, index)
        return {field.key: _entry_text(field, _field_value(record, field)) for field in FORMS[section]}

    def set_fields(self, section, index, values):
        record = dict(self._record(section, index))
        original = self.values(section, index)
        conditions = dict(record.get("conditions") or {})
        conditions_changed = False
        for field in FORMS[section]:
            if field.key not in values or values[field.key] == original[field.key]:
                if section == "bands" and field.kind == "required number" and not original[field.key]:
                    raise ValueError("Enter a numeric Raman shift.")
                continue
            value = _parse(field, values[field.key])
            if field.kind == "sources" and any(item not in dict(self.options(field)) for item in value or ()):
                raise ValueError("Choose existing sources.")
            if field.kind in {"profile", "choice"} and value is not None and value not in dict(self.options(field)):
                raise ValueError(f"{field.label}: choose a listed value.")
            fields = record
            key = field.key
            if key.startswith("conditions."):
                fields, key = conditions, key.removeprefix("conditions.")
                conditions_changed = True
            if value is None:
                fields.pop(key, None)
            else:
                fields[key] = value
        if conditions_changed:
            record["conditions"] = conditions
        if section == "card":
            self._data["source_ids"] = record.pop("source_ids", [])
            if "source_ids" in self._data["metadata"]:
                record["source_ids"] = self._data["metadata"]["source_ids"]
            self._data["metadata"] = record
        elif index is not None:
            self._data[section][index] = record
        elif section != "profiles":
            if section == "sources":
                record["id"] = _new_id(self._data[section], "source")
            self._data[section].append(record)
        else:
            raise ValueError("Attach a spectrum to add a profile.")

    def attach_spectrum(self, path, index=None):
        from vibrational_finder.core.task_runtime import run_core_task
        from vibrational_finder.io.autodetect import declared_spectrum_units
        from vibrational_finder.io.xy_loader import load_raman_spectrum

        def load():
            spectrum = load_raman_spectrum(path, name=Path(path).stem, reference=True)
            return spectrum, declared_spectrum_units(path)

        spectrum, units = run_core_task(load)
        profile = dict(self._record("profiles", index))
        profile.update(x=list(spectrum.x), y=list(spectrum.y))
        if index is None:
            profile.update(id=_new_id(self._data["profiles"], "measurement"),
                           x_unit=units[0] or None, y_unit=units[1] or None, state="raw")
            self._data["profiles"].append(profile)
            if not self._data["metadata"].get("name") and not self._data["metadata"].get("formula"):
                self._data["metadata"]["name"] = Path(path).stem
        else:
            profile.update(x_unit=units[0] or None, y_unit=units[1] or None, state="raw")
            profile.pop("source_path", None)
            self._data["profiles"][index] = profile

    def remove(self, section, index):
        item = self._data[section][index]
        if section == "sources" and any(
            item["id"] in (row.get("source_ids") or ()) for row in
            (self._data, *self._data["profiles"], *self._data["bands"])
        ):
            raise ValueError("Unlink this source from the card, profiles and bands before removing it.")
        if section == "profiles" and any(band.get("profile_id") == item["id"] for band in self._data["bands"]):
            raise ValueError("Unlink this profile from its bands before removing it.")
        del self._data[section][index]

    def profile_tools_document(self, index):
        """Give an optional numerical editor only the selected profile and its bands."""
        profile = self._data["profiles"][index] if index is not None else None
        profile_id = profile["id"] if profile else None
        return deepcopy({
            "format": CARD_FORMAT, "version": CARD_VERSION, "kind": "raman",
            "metadata": {"name": self._data["metadata"].get("name") or "Raman"},
            "sources": self._data["sources"], "source_ids": [],
            "profiles": [profile] if profile else [],
            "bands": [band for band in self._data["bands"] if band.get("profile_id") == profile_id],
        })

    def apply_profile_tools(self, index, payload):
        profile = self._data["profiles"][index] if index is not None else None
        profile_id = profile["id"] if profile else None
        updated = reference_profiles(payload)
        if profile is not None and updated and (updated[0]["x"] != profile["x"] or updated[0]["y"] != profile["y"]):
            profile.update(x=updated[0]["x"], y=updated[0]["y"], state="processed")
        replacements = []
        for band in payload["bands"]:
            updated_band = {key: value for key, value in band.items() if key != "profile_id"}
            if profile_id is not None:
                updated_band["profile_id"] = profile_id
            replacements.append(updated_band)
        pending = iter(replacements)
        bands = []
        for band in self._data["bands"]:
            chosen = next(pending, None) if band.get("profile_id") == profile_id else band
            if chosen is not None:
                bands.append(chosen)
        self._data["bands"] = [*bands, *pending]

    def native_payload(self):
        return deepcopy(self._data)

    def payload(self):
        document = self.native_payload()
        if self._legacy and not document["sources"] and not document["source_ids"] and not any(
            item.get("source_ids") or item.get("profile_id") for item in document["bands"]
        ):
            profiles = document["profiles"]
            initial = [self._initial_profile] if self._initial_profile is not None else []
            if profiles == initial:
                result = {**self._legacy, "metadata": document["metadata"], "bands": document["bands"]}
                return validate_reference_card(result)
        return validate_reference_card(document)
