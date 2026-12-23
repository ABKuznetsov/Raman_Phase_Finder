"""Export the raw Raman reference, without any search/plot alignment."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from math import isfinite
from os.path import lexists
from pathlib import Path, PureWindowsPath
import re
from typing import TYPE_CHECKING

from vibrational_finder.cancellation import JobCancelled, checkpoint
from vibrational_finder.core.models import SignalKind
from vibrational_finder.core.spectral_metadata import excitation_wavelength_nm
from vibrational_finder.interface_model.language import tr
from vibrational_finder.models import CompoundCandidate, SpectralBand, VibrationalMatchResult
from vibrational_finder.services.reference_card_io import CARD_FORMAT, CARD_VERSION, write_reference_card

if TYPE_CHECKING:
    from vibrational_finder.reference_card_work import ReferenceCardRequest


@dataclass(frozen=True, slots=True)
class ReferenceExportRequest:
    items: tuple[VibrationalMatchResult | ReferenceCardRequest, ...]
    destination: Path
    suffix: str
    batch: bool = False
    codec_writer: Callable[[Path, dict], Path] | None = None
    overwrite: bool = False


@dataclass(frozen=True, slots=True)
class ReferenceExportOutcome:
    request: ReferenceExportRequest
    saved: tuple[Path, ...]
    errors: tuple[str, ...]

    @property
    def message(self) -> str:
        return tr("Exported {count} reference card(s).").format(count=len(self.saved))

    @property
    def warnings(self) -> tuple[str, ...]:
        if len(self.errors) <= 8:
            return self.errors
        return (*self.errors[:8], tr("… and {count} more").format(count=len(self.errors) - 8))


def _record_id(value: str) -> str:
    value = value.strip()
    if Path(value).is_absolute() or PureWindowsPath(value).drive or value.casefold().startswith("file:"):
        return ""
    return value


def reference_export_payload(candidate: CompoundCandidate, fallback_bands: Sequence[SpectralBand] = ()) -> dict:
    if candidate.kind is SignalKind.FTIR:
        raise ValueError("Only Raman reference cards can be exported.")
    if candidate.card_payload is not None:
        return candidate.card_payload
    metadata = {
        field: candidate.metadata[field]
        for field in ("mineral", "origin", "citation", "doi", "url", "description", "sample", "sample_form",
                      "instrument", "orientation", "polarization", "acquisition_mode")
        if candidate.metadata.get(field)
    }
    metadata.update(name=candidate.name or _record_id(candidate.entry_id), formula=candidate.formula)
    if "url" in metadata and not _record_id(str(metadata["url"])):
        metadata.pop("url")
    laser = excitation_wavelength_nm(candidate)
    if laser is not None:
        metadata["laser_nm"] = laser
    bands = candidate.band_set.bands if candidate.band_set and candidate.band_set.bands else fallback_bands
    source = {"id": "reference-source", "type": "database"} if candidate.source else {
        "id": "reference-source", "type": "unknown",
    }
    if candidate.source:
        source["database"] = candidate.source
    if entry_id := _record_id(candidate.entry_id):
        source["record_id"] = entry_id
    source.update({field: metadata[field] for field in ("citation", "doi", "url") if field in metadata})
    sources = [source]
    source_ids = ["reference-source"]
    if metadata.get("doi") or metadata.get("citation"):
        sources.append({"id": "literature", "type": "literature", **{
            field: metadata[field] for field in ("doi", "citation") if field in metadata
        }})
        source_ids.append("literature")
    profiles = []
    reference = candidate.reference
    if reference is not None and len(reference.x) == len(reference.y):
        points = [(float(x), float(y)) for x, y in zip(reference.x, reference.y)
                  if isfinite(float(x)) and isfinite(float(y))]
        if len(points) >= 2:
            x, y = zip(*points)
            profiles.append({
                "id": "source-profile", "x": list(x), "y": list(y),
                "x_unit": reference.x_unit or None, "y_unit": reference.y_unit or None,
                "conditions": {field: metadata[field] for field in (
                    "laser_nm", "sample_form", "instrument", "orientation", "polarization", "acquisition_mode",
                ) if field in metadata},
                "source_ids": source_ids,
            })
    return {
        "format": CARD_FORMAT, "version": CARD_VERSION, "kind": "raman",
        "source": candidate.source, "entry_id": _record_id(candidate.entry_id), "metadata": metadata,
        "sources": sources, "source_ids": source_ids, "profiles": profiles,
        "bands": [
            {"position_cm1": float(band.position),
             "intensity": float(band.intensity) if isfinite(float(band.intensity)) and band.intensity > 0 else None,
             "fwhm_cm1": float(band.width) if isfinite(float(band.width)) and band.width > 0 else None,
             "mode": band.mode, "assignment": band.assignment, "symmetry": band.symmetry,
             "polarization": band.polarization, "orientation": band.orientation, "comment": band.source_comment,
             "source_ids": source_ids}
            for band in bands if isfinite(float(band.position))
        ],
    }


def reference_file_stem(name: str, source: str, entry_id: str) -> str:
    stem = re.sub(r'[^\w .-]+', '_', ' - '.join(part for part in (name, source, _record_id(entry_id)) if part))
    return stem.strip(" ._-")[:64].rstrip(" .") or "Raman reference"


def _publish_batch_card(folder: Path, stem: str, suffix: str, publish: Callable[[Path], Path]) -> Path:
    number = 1
    while True:
        checkpoint()
        tail = "" if number == 1 else f" ({number})"
        target = folder / f"{stem}{tail}{suffix}"
        if not lexists(target):
            try:
                return publish(target)
            except FileExistsError:
                if not lexists(target):
                    raise
                # Another writer created this name while this card was prepared.
        number += 1


class ReferenceExportController:
    def __init__(self, apply: Callable[[ReferenceExportOutcome], bool]) -> None:
        self.apply_if_current = apply

    def run(self, request: ReferenceExportRequest) -> ReferenceExportOutcome:
        saved, errors = [], []
        for item in request.items:
            checkpoint()
            candidate = item.candidate if isinstance(item, VibrationalMatchResult) else item.record
            name = candidate.name or candidate.entry_id
            try:
                if not isinstance(item, VibrationalMatchResult):
                    from vibrational_finder.reference_card_work import load_reference_card

                    item = item.cached if item.cached is not None else load_reference_card(item.source, item.record)
                payload = reference_export_payload(item.candidate, item.reference_bands)
                def publish(target: Path) -> Path:
                    if request.codec_writer is None:
                        return write_reference_card(target, payload, overwrite=request.overwrite and not request.batch)
                    try:
                        return request.codec_writer(target, payload)
                    except (FileExistsError, JobCancelled):
                        raise
                    except (Exception, SystemExit) as exc:
                        raise ValueError(str(exc) or "The installed format could not export this card.") from exc

                if request.batch:
                    stem = reference_file_stem(name, candidate.source, candidate.entry_id)
                    saved.append(_publish_batch_card(request.destination, stem, request.suffix, publish))
                else:
                    saved.append(publish(request.destination))
            except (OSError, ValueError, RuntimeError) as exc:
                errors.append(f"{name}: {exc}")
        return ReferenceExportOutcome(request, tuple(saved), tuple(errors))
