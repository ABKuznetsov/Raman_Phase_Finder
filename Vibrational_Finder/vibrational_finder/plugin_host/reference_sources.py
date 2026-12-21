"""Adapt the public ReferenceSource contract to Finder's catalog and search."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from math import isfinite

from vibrational_finder.cancellation import JobCancelled, checkpoint
from vibrational_finder.core.app_paths import app_data_root
from vibrational_finder.core.data_sources import SourceQuery
from vibrational_finder.core.models import CandidateRecord, SignalKind
from vibrational_finder.models import ReferenceBandSet, ReferenceSpectrum, SpectralBand
from vibrational_finder.plugin_api.data import (
    ReferenceCard, ReferenceFetchRequest, ReferenceFetchResult, ReferenceKey,
    ReferenceSearchRequest, ReferenceSearchResult,
)
from vibrational_finder.plugin_host.compute_context import HostComputeContext
from vibrational_finder.plugins import PluginRegistry, RegisteredContribution
from vibrational_finder.plugins.installed_loader import require_active_contribution
from vibrational_finder.plugins.package_store import PluginStore
from vibrational_finder.services.reference_card_io import is_raman_shift_unit, validate_reference_card


_PAGE_SIZE = 100
_BROWSE_LIMIT = 5000


def _validated_text(value: str | None, limit: int, *, required: bool = False) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or len(value) > limit or "\x00" in value or (required and not value.strip()):
        raise ValueError("Invalid reference source text or identifier.")
    return value


def _card_payload(card: ReferenceCard, source: str) -> dict:
    if (len(card.bands) > 1024 or len(card.sources) > 128 or len(card.profiles) > 32
            or sum(len(profile.spectrum.x) for profile in card.profiles if profile.spectrum is not None) > 500_000):
        raise ValueError("The reference card exceeds the import limits.")
    metadata = {name: _validated_text(getattr(card, name), 4096) for name in
                ("name", "formula", "alternative_name", "origin", "citation", "doi", "notes")}
    if card.conditions is not None:
        metadata.update({key: value for key, value in asdict(card.conditions).items() if value is not None})
    sources = []
    for origin in card.sources:
        values = asdict(origin)
        values["type"] = values.pop("kind")
        sources.append({key: value for key, value in values.items() if value is not None})
    profiles = []
    for profile in card.profiles:
        view = profile.spectrum
        if view is None:
            raise ValueError("The reference source did not return the requested profile samples.")
        profiles.append({
            "id": profile.id, "x": list(view.x), "y": list(view.y),
            "x_unit": view.x_unit, "y_unit": view.y_unit, "state": profile.state,
            "conditions": asdict(profile.conditions) if profile.conditions is not None else {},
            "source_ids": list(profile.source_ids),
        })
    bands = []
    for line in card.bands:
        values = asdict(line)
        values.pop("band")
        values["source_ids"] = list(line.source_ids)
        band = line.band
        if any(value is not None and (type(value) not in (int, float) or not isfinite(value))
               for value in (band.position, band.intensity, band.width, band.uncertainty, line.confidence_value)):
            raise ValueError("The reference card contains a non-finite line parameter.")
        if band.width is not None and band.width < 0:
            raise ValueError("A reference line width cannot be negative.")
        values.update(position_cm1=band.position, intensity=band.intensity, fwhm_cm1=band.width,
                      mode=_validated_text(band.mode, 256), assignment=_validated_text(band.vibration, 4096),
                      uncertainty_cm1=band.uncertainty)
        bands.append({key: value for key, value in values.items() if value is not None})
    return validate_reference_card({
        "format": "vibrational-reference", "version": 2, "kind": "raman", "source": source,
        "entry_id": card.key.entry_id, "metadata": metadata, "source_ids": list(card.source_ids),
        "sources": sources, "profiles": profiles, "bands": bands,
    })


@dataclass(frozen=True, slots=True)
class PluginReferenceSource:
    entry: RegisteredContribution
    registry: PluginRegistry

    @property
    def name(self) -> str:
        return self.entry.contribution.label

    def checked_provider(self):
        checkpoint()
        require_active_contribution(self.entry, self.registry, PluginStore(app_data_root() / "plugins"))
        return self.entry.contribution.implementation

    def _record_key(self, entry_id: str) -> str:
        return f"plugin:{self.entry.plugin_id}:{self.entry.contribution.id}:{entry_id}"

    def search(self, query: SourceQuery) -> list[CandidateRecord]:
        if query.kind not in (SignalKind.RAMAN, SignalKind.UNKNOWN):
            return []
        seen: set[str] = set()
        cursors: set[str] = set()
        records: list[CandidateRecord] = []
        cursor = None
        # Bound remote or local work alike, without passing the observed trace.
        for _ in range(_BROWSE_LIMIT // _PAGE_SIZE):
            request = ReferenceSearchRequest(
                query.text, query.formula or None, query.required_elements, query.excluded_elements,
                limit=_PAGE_SIZE, cursor=cursor,
            )
            provider = self.checked_provider()
            try:
                page = provider.search(request, HostComputeContext())
            except JobCancelled:
                raise
            except (Exception, SystemExit) as exc:
                raise ValueError(f"{self.name} could not search its catalog.") from exc
            self.checked_provider()
            if not isinstance(page, ReferenceSearchResult) or len(page.candidates) > request.limit:
                raise ValueError("Invalid result page from the reference source.")
            for candidate in page.candidates:
                key = candidate.key
                if not isinstance(key, ReferenceKey) or key.source_id != self.entry.contribution.id:
                    raise ValueError("The reference source returned an entry outside its namespace.")
                entry_id = _validated_text(key.entry_id, 256, required=True)
                if entry_id in seen:
                    raise ValueError("The reference source returned a duplicate entry.")
                seen.add(entry_id)
                formula = _validated_text(candidate.formula, 512)
                if not query.allows_formula(formula):
                    continue
                revision = _validated_text(candidate.revision, 256)
                records.append(CandidateRecord(
                    self._record_key(entry_id), self.name, entry_id, _validated_text(candidate.name, 512) or formula,
                    formula, SignalKind.RAMAN, {"plugin_reference_revision": revision},
                ))
            if page.next_cursor is None:
                break
            cursor = _validated_text(page.next_cursor, 1024, required=True)
            if cursor in cursors:
                raise ValueError("The reference source repeated a search continuation.")
            cursors.add(cursor)
        return records

    def load_spectrum(self, candidate: CandidateRecord) -> ReferenceSpectrum:
        if candidate.source != self.name or candidate.key != self._record_key(candidate.entry_id):
            raise ValueError("This reference does not belong to the selected source.")
        request = ReferenceFetchRequest(
            ReferenceKey(self.entry.contribution.id, candidate.entry_id),
            candidate.metadata.get("plugin_reference_revision") or None,
        )
        provider = self.checked_provider()
        try:
            fetched = provider.fetch(request, HostComputeContext())
        except JobCancelled:
            raise
        except (Exception, SystemExit) as exc:
            raise ValueError(f"{self.name} could not fetch this reference.") from exc
        self.checked_provider()
        card = fetched.card if isinstance(fetched, ReferenceFetchResult) and fetched.status == "found" else None
        if (not isinstance(card, ReferenceCard) or card.key != request.key
                or (request.expected_revision is not None and card.revision != request.expected_revision)):
            raise ValueError("The requested reference and revision are unavailable.")
        payload = _card_payload(card, self.name)
        # Keep all reported profiles in the card, but do not attempt to match
        # a non-Raman-shift or unreported axis as cm^-1.
        profile = next((p for p in payload["profiles"] if is_raman_shift_unit(p["x_unit"])), None)
        bands = [
            SpectralBand(
                position=float(b["position_cm1"]), intensity=float(b.get("intensity") or 0.0),
                width=float(b.get("fwhm_cm1") or 0.0), mode=b.get("mode") or "",
                assignment=b.get("assignment") or "", symmetry=b.get("symmetry") or "",
                polarization=b.get("polarization") or "", orientation=b.get("orientation") or "",
                source_comment=b.get("comment") or "",
            )
            for b in payload["bands"]
        ]
        if profile is None and not bands:
            raise ValueError("This card has neither Raman line positions nor a compatible Raman-shift profile.")
        return ReferenceSpectrum(
            x=profile["x"] if profile is not None else [], y=profile["y"] if profile is not None else [],
            kind=SignalKind.RAMAN, name=payload["metadata"]["name"] or candidate.name,
            x_unit="cm-1", y_unit=profile["y_unit"] if profile is not None else "",
            record=candidate, card_payload=payload,
            band_set=ReferenceBandSet(bands=bands, origin=payload["metadata"]["origin"] or "unknown",
                                      extraction_method="external/reference-source"),
        )
