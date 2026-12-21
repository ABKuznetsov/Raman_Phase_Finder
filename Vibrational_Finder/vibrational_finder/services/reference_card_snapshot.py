"""Project native cards and legacy records onto the public Raman snapshot.

These are host-side projections, not source readers. The caller chooses the
public identity and data revision and supplies any samples it has loaded.
"""

from __future__ import annotations

from math import isfinite
from pathlib import PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING, cast

from vibrational_finder.core.models import SignalKind
from vibrational_finder.core.spectral_metadata import excitation_wavelength_nm
from vibrational_finder.models import spectrum_kind
from vibrational_finder.plugin_api.background import SpectrumView
from vibrational_finder.plugin_api.common import BandView
from vibrational_finder.plugin_api.data import (
    MeasurementConditions,
    ReferenceCard,
    ReferenceKey,
    ReferenceLine,
    ReferenceOrigin,
    ReferenceProfile,
    ReferenceSourceKind,
)

if TYPE_CHECKING:
    from vibrational_finder.core.models import CandidateRecord
    from vibrational_finder.models import ReferenceBandSet, ReferenceSpectrum, SpectralBand


_SOURCE_KINDS = {"literature", "database", "measurement", "calculation", "unknown"}
_NUMBER_CONDITIONS = ("laser_nm", "temperature_K", "laser_power_mW", "integration_time_s")
_TEXT_CONDITIONS = (
    "pressure", "sample_form", "orientation", "polarization", "instrument", "resolution",
    "acquisition_mode", "operator", "laboratory", "measurement_date",
)


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _identifier_text(value: object) -> str | None:
    text = _text(value)
    if text is not None:
        candidate = text.strip()
        if (
            candidate.lower().startswith("file:")
            or PurePosixPath(candidate).is_absolute()
            or bool(PureWindowsPath(candidate).drive)
            or candidate.startswith("\\")
        ):
            return None
    return text


def _number(value: object, field: str, *, optional: bool = True) -> float | None:
    if optional and (value is None or value == ""):
        return None
    try:
        if isinstance(value, bool):
            raise TypeError
        number = float(value)
        if isfinite(number):
            return number
    except (TypeError, ValueError, OverflowError):
        pass
    raise ValueError(f"{field} must be a finite number.")


def _objects(value: object, label: str) -> list[dict]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValueError(f"{label} must be a list of objects.")
    return value


def _object(value: object, label: str) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object.")
    return value


def _conditions(values: dict, *, laser_nm: float | None = None) -> MeasurementConditions | None:
    known = {}
    for field in _NUMBER_CONDITIONS:
        try:
            value = _number(values.get(field), field)
        except ValueError:
            continue  # Historical text metadata need not contain a numeric measurement.
        if value is not None and value >= 0 and not (field == "laser_nm" and value == 0):
            known[field] = value
    if laser_nm is not None:
        known["laser_nm"] = laser_nm
    for field in _TEXT_CONDITIONS:
        value = values.get(field)
        if field in {"pressure", "resolution"} and type(value) in {int, float}:
            value = str(value)
        if text := _text(value):
            known[field] = text
    return MeasurementConditions(**known) if known else None


def _links(value: object, ids: set[str]) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or any(not isinstance(item, str) or item not in ids for item in value):
        raise ValueError("Reference source links must name sources declared on this card.")
    return tuple(value)


def _scope(key: ReferenceKey, revision: str | None) -> None:
    if not isinstance(key, ReferenceKey) or not _identifier_text(key.source_id) or not _identifier_text(key.entry_id):
        raise ValueError("A reference snapshot requires a host-selected source ID and opaque entry ID.")
    if revision is not None and not _text(revision):
        raise ValueError("A reference revision must be nonempty text or None.")


def _spectrum(x: object, y: object, x_unit: object, y_unit: object, *, minimum: int = 1) -> SpectrumView:
    if not isinstance(x, (list, tuple)) or not isinstance(y, (list, tuple)):
        raise ValueError("Reference profile axes must be paired sequences.")
    if len(x) != len(y) or len(x) < minimum:
        raise ValueError(f"Reference profiles must contain at least {minimum} paired samples.")
    units = (x_unit if x_unit is not None else "", y_unit if y_unit is not None else "")
    if any(not isinstance(unit, str) for unit in units):
        raise ValueError("Reference profile units must be text.")
    return SpectrumView(
        tuple(cast(float, _number(item, "Profile x", optional=False)) for item in x),
        tuple(cast(float, _number(item, "Profile y", optional=False)) for item in y),
        *units,
    )


def _native_band(item: dict, source_ids: set[str], profile_ids: set[str]) -> ReferenceLine:
    profile_id = item.get("profile_id")
    if profile_id is not None and (not isinstance(profile_id, str) or profile_id not in profile_ids):
        raise ValueError("Reference band links must name a profile declared on this card.")
    return ReferenceLine(
        band=BandView(
            position=cast(float, _number(item.get("position_cm1"), "Band position", optional=False)),
            intensity=_number(item.get("intensity"), "Band intensity"),
            width=_number(item.get("fwhm_cm1"), "Band FWHM"),
            mode=_text(item.get("mode")),
            vibration=_text(item.get("assignment")),
            uncertainty=_number(item.get("uncertainty_cm1"), "Band uncertainty"),
        ),
        intensity_label=_text(item.get("intensity_label")),
        symmetry=_text(item.get("symmetry")),
        orientation=_text(item.get("orientation")),
        polarization=_text(item.get("polarization")),
        confidence=_text(item.get("confidence")),
        confidence_value=_number(item.get("confidence_value"), "Band confidence"),
        comment=_text(item.get("comment")),
        profile_id=profile_id,
        source_ids=_links(item.get("source_ids"), source_ids),
    )


def snapshot_reference_payload(
    payload: dict,
    key: ReferenceKey,
    *,
    include_profile_samples: bool = True,
    revision: str | None = None,
) -> ReferenceCard:
    """Project host-read .rref, project-embedded or historical JSON data.

    Native source/band/profile order and links are retained. The listing path
    skips sample traversal; it does not change how the host read the payload.
    """
    _scope(key, revision)
    version = payload.get("version", 1)
    if payload.get("format", "vibrational-reference") != "vibrational-reference" or type(version) is not int or version not in {1, 2}:
        raise ValueError("Expected a supported vibrational-reference card.")
    metadata = _object(payload.get("metadata"), "Reference metadata")
    if spectrum_kind(_text(payload.get("kind") or metadata.get("method"))) is not SignalKind.RAMAN:
        raise ValueError("Only Raman reference cards can be projected.")

    sources = []
    source_ids: set[str] = set()
    for item in _objects(payload.get("sources"), "Reference sources"):
        source_id = _identifier_text(item.get("id"))
        kind = _text(item.get("type")) or ("unknown" if version == 1 else None)
        if source_id is None or source_id in source_ids or kind not in _SOURCE_KINDS:
            raise ValueError("Reference sources need unique IDs and a supported type.")
        source_ids.add(source_id)
        sources.append(ReferenceOrigin(
            id=source_id, kind=cast(ReferenceSourceKind, kind), citation=_text(item.get("citation")),
            doi=_identifier_text(item.get("doi")), url=_identifier_text(item.get("url")),
            database=_identifier_text(item.get("database")), record_id=_identifier_text(item.get("record_id")),
            laboratory=_text(item.get("laboratory")),
        ))

    if version == 1:
        old = _object(payload.get("profile"), "Reference profile")
        raw_profiles = [old] if old.get("x") or old.get("y") else []
    else:
        raw_profiles = _objects(payload.get("profiles"), "Reference profiles")
    profiles = []
    profile_ids: set[str] = set()
    for item in raw_profiles:
        profile_id = _identifier_text(item.get("id")) or ("measurement-1" if version == 1 else None)
        if profile_id is None or profile_id in profile_ids:
            raise ValueError("Reference profiles need unique IDs.")
        profile_ids.add(profile_id)
        profiles.append(ReferenceProfile(
            id=profile_id,
            spectrum=_spectrum(
                item.get("x"), item.get("y"), item.get("x_unit"), item.get("y_unit"), minimum=2 if version == 2 else 1,
            )
            if include_profile_samples else None,
            state=_text(item.get("state")),
            conditions=_conditions(_object(item.get("conditions"), "Reference profile conditions")),
            source_ids=_links(item.get("source_ids"), source_ids),
        ))

    bands = tuple(
        _native_band(item, source_ids, profile_ids)
        for item in _objects(payload.get("bands"), "Reference bands")
        if version != 1 or item.get("position_cm1") not in (None, "")
    )
    if not bands and not profiles:
        raise ValueError("A native reference card must contain bands or a profile.")
    return ReferenceCard(
        key=key, name=_text(metadata.get("name")), formula=_text(metadata.get("formula")),
        alternative_name=_text(metadata.get("alternative_name")), origin=_text(metadata.get("origin")),
        citation=_text(metadata.get("citation")), doi=_identifier_text(metadata.get("doi")),
        conditions=_conditions(metadata), notes=_text(metadata.get("notes")), revision=revision,
        sources=tuple(sources), source_ids=_links(payload.get("source_ids"), source_ids),
        bands=bands, profiles=tuple(profiles),
    )


def _legacy_band(item: SpectralBand) -> ReferenceLine:
    width = _number(item.width, "Band FWHM")
    confidence = _number(item.confidence, "Band confidence")
    return ReferenceLine(
        band=BandView(
            position=cast(float, _number(item.position, "Band position", optional=False)),
            intensity=_number(item.intensity, "Band intensity"),
            width=width if width is not None and width > 0 else None,
            mode=_text(item.mode), vibration=_text(item.assignment),
        ),
        symmetry=_text(item.symmetry), orientation=_text(item.orientation), polarization=_text(item.polarization),
        # The legacy model uses 1.0 even if no confidence was reported.
        confidence_value=confidence if confidence != 1.0 else None,
        comment=_text(item.source_comment),
    )


def snapshot_reference_record(
    key: ReferenceKey,
    record: CandidateRecord,
    *,
    reference: ReferenceSpectrum | None = None,
    band_set: ReferenceBandSet | None = None,
    has_profile: bool = False,
    include_profile_samples: bool = True,
    revision: str | None = None,
) -> ReferenceCard:
    """Project legacy loaded data without re-reading files or detecting bands.

    A caller must supply Raman-shift bands and hydrate a reported profile for
    a full fetch. The legacy model does not retain every native RREF field.
    Prefer the native payload when it is available.
    """
    _scope(key, revision)
    if record.kind is SignalKind.FTIR or (reference is not None and reference.kind is SignalKind.FTIR):
        raise ValueError("Only Raman reference records can be projected.")
    metadata = record.metadata
    conditions = _conditions(metadata, laser_nm=excitation_wavelength_nm(record))
    citation = _text(metadata.get("citation"))
    doi = _identifier_text(metadata.get("doi"))
    url = _identifier_text(metadata.get("reference_url")) or _identifier_text(metadata.get("url"))
    database = _identifier_text(metadata.get("reference_database")) or _identifier_text(metadata.get("database"))
    if database is None and record.source in {"RRUFF", "ROD"}:
        database = record.source
    record_id = _identifier_text(metadata.get("reference_record_id")) or _identifier_text(record.entry_id)
    laboratory = _text(metadata.get("laboratory"))
    sources = ()
    if any((citation, doi, url, database, record_id, laboratory)):
        sources = (ReferenceOrigin(
            id="source-1", kind="database" if database else ("literature" if citation or doi else "unknown"),
            citation=citation, doi=doi, url=url, database=database, record_id=record_id, laboratory=laboratory,
        ),)
    source_ids = tuple(source.id for source in sources)

    selected_bands = band_set if band_set is not None else reference.band_set if reference is not None else None
    bands = tuple(_legacy_band(item) for item in selected_bands.bands) if selected_bands is not None else ()
    has_axes = reference is not None and (len(reference.x) > 0 or len(reference.y) > 0)
    profiles = ()
    if has_profile or has_axes:
        spectrum = None
        if include_profile_samples:
            if reference is None or not has_axes:
                raise ValueError("Reference profile samples were not loaded by the host.")
            spectrum = _spectrum(reference.x, reference.y, reference.x_unit, reference.y_unit)
        profiles = (ReferenceProfile(id="source-profile", spectrum=spectrum, conditions=conditions, source_ids=source_ids),)

    return ReferenceCard(
        key=key, name=_text(record.name), formula=_text(record.formula),
        alternative_name=_text(metadata.get("alternative_name")),
        origin=_text(metadata.get("origin")) or _text(metadata.get("library_type"))
        or _text(metadata.get("determination_method"))
        or (_text(selected_bands.origin) if selected_bands is not None else None),
        citation=citation, doi=doi, conditions=conditions, notes=_text(metadata.get("notes")), revision=revision,
        sources=sources, source_ids=source_ids, bands=bands, profiles=profiles,
    )
