"""Browse built-in Raman references and manage portable cards without Qt."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import re
import sqlite3
from typing import TYPE_CHECKING
from zipfile import BadZipFile

from vibrational_finder.cancellation import JobCancelled, checkpoint
from vibrational_finder.core.cache import app_cache_dir
from vibrational_finder.core.chemistry import parse_formula_elements
from vibrational_finder.core.data_sources import SourceQuery
from vibrational_finder.core.models import CandidateRecord, SignalKind
from vibrational_finder.core.spectral_metadata import excitation_wavelength_nm
from vibrational_finder.interface_model.reference_browsing import ENABLED_REFERENCE_SOURCES
from vibrational_finder.models import ReferenceBandSet, ReferenceSpectrum, spectrum_kind
from vibrational_finder.plugin_api.data import (
    ReferenceCandidate, ReferenceEditSnapshot, ReferenceEditTarget, ReferenceFetchRequest, ReferenceFetchResult, ReferenceKey,
    ReferenceSearchRequest, ReferenceSearchResult, ReferenceSourceInfo,
)
from vibrational_finder.services.reference_card_io import (
    reference_profiles, reference_revision, validate_reference_card, write_reference_card, write_reference_with_codec,
)
from vibrational_finder.services.reference_card_snapshot import snapshot_reference_payload, snapshot_reference_record
from vibrational_finder.services.user_reference_store import UserReferenceStore

if TYPE_CHECKING:
    from vibrational_finder.project_state import VibrationalProjectState
    from vibrational_finder.services.rod_source import RodSource
    from vibrational_finder.services.rruff_source import RruffSource
    from vibrational_finder.services.spectroscopy_source_catalog import CatalogSourceHandle


_CACHED_NAMES = {"rruff": "RRUFF", "rod": "ROD"}
_LOCAL_IDS = ("user", "project", *_CACHED_NAMES)
_CURSOR = re.compile(r"([0-9]{1,10})\.([0-9a-f]{64})")
_ELEMENT = re.compile(r"[A-Z][a-z]?")


def _key(source_id: str, native_id: str) -> ReferenceKey:
    # Native IDs may contain local paths; those are never a frontend key.
    return ReferenceKey(source_id, sha256(native_id.encode("utf-8", "surrogatepass")).hexdigest())


@dataclass(frozen=True, slots=True)
class _Row:
    key: ReferenceKey
    name: str
    formula: str
    entry_id: str = ""
    payload: dict | None = None
    record: CandidateRecord | None = None
    reference: ReferenceSpectrum | None = None
    band_set: ReferenceBandSet | None = None
    managed_profile: bool = False

    @property
    def revision(self) -> str | None:
        # A reported revision pins the authored payload, not the format
        # version. Cached indexes and legacy project traces aren't versioned.
        if self.payload is None:
            return (self.record.metadata.get("plugin_reference_revision") or None) if self.record is not None else None
        return reference_revision(self.payload)

    @property
    def has_profiles(self) -> bool:
        if self.payload is not None:
            return bool(reference_profiles(self.payload))
        if self.reference is not None:
            return bool(self.reference.x and self.reference.y)
        return self.managed_profile or (self.key.source_id in _CACHED_NAMES and self.record is not None
                and bool(self.record.metadata.get("member")))

    def candidate(self, source_name=None) -> ReferenceCandidate:
        if self.payload is not None:
            lines = any(line.get("position_cm1") not in (None, "") for line in self.payload.get("bands") or ())
        elif self.key.source_id in _CACHED_NAMES or self.managed_profile:
            lines = None  # Do not query/index lines for each result row.
        else:
            lines = bool(self.band_set and self.band_set.bands)
        laser = excitation_wavelength_nm(self.record) if self.record is not None else None
        return ReferenceCandidate(
            self.key, self.name or None, self.formula or None, self.revision, lines, self.has_profiles,
            source_name, laser,
        )


def _user_row(native_id: str, payload: dict) -> _Row:
    metadata = payload.get("metadata") or {}
    name = str(metadata.get("name") or metadata.get("formula") or "Untitled reference")
    formula = str(metadata.get("formula") or "")
    entry_id = str(payload.get("entry_id") or native_id)
    from vibrational_finder.services.editable_reference import _searchable_profile

    profile_conditions = _searchable_profile(payload).get("conditions") or {}
    search_metadata = dict(metadata)
    if profile_conditions.get("laser_nm") not in (None, ""):
        search_metadata["laser_nm"] = profile_conditions["laser_nm"]
    record = CandidateRecord(f"UserReference:{native_id}:raman", "User Library", entry_id, name, formula,
                             SignalKind.RAMAN, search_metadata)
    return _Row(_key("user", native_id), name, formula, entry_id, payload=payload, record=record)


class LocalReferenceCatalog:
    """Browse built-in references and explicitly connected spectroscopy sources."""

    def __init__(self, cache_root: str | Path | None = None, *, project: VibrationalProjectState | None = None,
                 settings=None, store: UserReferenceStore | None = None) -> None:
        self._root = (Path(cache_root) if cache_root is not None else app_cache_dir(create=False)).absolute()
        self._project = project
        self._store = store if store is not None else UserReferenceStore(self._root / "user_references")
        self._cached_page_keys: dict[ReferenceKey, str] = {}
        self._managed_page: dict[ReferenceKey, _Row] = {}
        self._page_records: dict[ReferenceKey, CandidateRecord] = {}
        self._settings = settings

    @property
    def project(self):
        return self._project

    def sources(self, *, managed_rows=None) -> tuple[ReferenceSourceInfo, ...]:
        from vibrational_finder.services.reference_cache import ReferenceSpectrumCache

        have_user_cards = self._store.path.is_file() or any(self._store.root.glob("*.vsref"))
        user = ReferenceSourceInfo("user", "User Library", "ready" if have_user_cards else "empty",
                                   None if have_user_cards else 0)
        count = len(self._project_rows()) if self._project is not None else None
        project = ReferenceSourceInfo(
            "project", "Project references", "unavailable" if count is None else "ready" if count else "empty", count,
        )
        sources = [user, project]
        for source_id, name in _CACHED_NAMES.items():
            path = self._root / source_id / "reference_index.sqlite"
            if not path.is_file():
                sources.append(ReferenceSourceInfo(source_id, name, "not_indexed", detail="No local index."))
                continue
            try:
                count = ReferenceSpectrumCache.count_existing_records(path, source=name, kind=SignalKind.RAMAN)
            except (OSError, sqlite3.Error):
                sources.append(ReferenceSourceInfo(source_id, name, "unavailable", detail="Local index cannot be read."))
            else:
                sources.append(ReferenceSourceInfo(source_id, name, "ready" if count else "empty", count))
        if self._settings is not None:
            for row in self._settings.rows() if managed_rows is None else managed_rows:
                if row.id in _LOCAL_IDS:
                    continue
                state = {"ready": "ready", "empty": "empty", "offline": "not_indexed",
                         "not checked": "not_indexed"}.get(row.status, "unavailable")
                sources.append(ReferenceSourceInfo(row.id, row.name, state, row.count, row.detail))
        return tuple(sources)

    def band_search_sources(self) -> tuple[CatalogSourceHandle, ...]:
        """Lazy, local-only inputs for the stock ranked search."""
        if self._settings is not None:
            self._settings.sync()
            return self._settings.catalog.enabled_handles(SignalKind.RAMAN)
        from vibrational_finder.project_state import ProjectUiState
        from vibrational_finder.services.editable_reference import EditableReferenceSource, USER_LIBRARY_NAME
        from vibrational_finder.services.spectroscopy_source_catalog import SourceDescriptor, SpectroscopySourceCatalog

        def user_library() -> EditableReferenceSource:
            return EditableReferenceSource(
                self._store.root, index_cache=False, store=self._store, migrate_cards=False,
            )

        raman = (SignalKind.RAMAN,)
        descriptors = [SourceDescriptor(USER_LIBRARY_NAME, raman, user_library, default_enabled=True)]
        descriptors.extend(
            SourceDescriptor(name, raman, lambda source=source_id: self._cached_source(source), default_enabled=True)
            for source_id, name in _CACHED_NAMES.items()
            if (self._root / source_id / "reference_index.sqlite").is_file()
        )
        enabled = dict(self._project.ui.enabled_sources) if self._project is not None else {}
        catalog = SpectroscopySourceCatalog(ProjectUiState(enabled_sources=enabled), self._project, descriptors)
        return catalog.enabled_handles(SignalKind.RAMAN)

    def search(self, source_id: str, request: ReferenceSearchRequest) -> ReferenceSearchResult:
        if self._settings is not None:
            self._settings.sync()
        scope = self._search_scope(source_id)
        if type(request.limit) is not int or not 1 <= request.limit <= 200:
            raise ValueError("Reference page size must be from 1 to 200.")
        if not isinstance(request.text, str) or not isinstance(request.formula, (str, type(None))):
            raise ValueError("Reference search requires text and an optional formula.")
        if len(request.text) > 512 or len(request.formula or "") > 160:
            raise ValueError("Reference query is too long.")
        elements = request.required_elements | request.excluded_elements
        if any(not isinstance(item, str) or not _ELEMENT.fullmatch(item) for item in elements):
            raise ValueError("Invalid element in reference search.")
        text = request.text.strip().casefold()
        required = request.required_elements | parse_formula_elements(request.formula or "")
        excluded = request.excluded_elements
        rows = []
        warnings = []
        managed_query = SourceQuery(text=request.text.strip(), kind=SignalKind.RAMAN,
                                    required_elements=frozenset(required), excluded_elements=excluded)
        for identifier, name in scope:
            checkpoint()
            try:
                matches = {}
                for row in self._rows(identifier, query=managed_query):
                    checkpoint()
                    if text and text not in f"{row.name} {row.formula} {row.entry_id} {name}".casefold():
                        continue
                    if managed_query.allows_formula(row.formula):
                        matches.setdefault(row.key, row)
                rows.extend(matches.values())
            except JobCancelled:
                raise
            except Exception:
                warnings.append(name)
        names = dict(scope)
        rows.sort(key=lambda row: (row.name.casefold(), names[row.key.source_id].casefold(), row.key.entry_id))

        query = [source_id, scope, text, sorted(required), sorted(excluded), request.limit]
        stamp = sha256(json.dumps(query).encode("ascii"))
        for row in rows:
            stamp.update(row.key.source_id.encode("ascii"))
            stamp.update(row.key.entry_id.encode("ascii"))
        token = stamp.hexdigest()
        offset = 0
        if request.cursor is not None:
            match = _CURSOR.fullmatch(request.cursor) if isinstance(request.cursor, str) else None
            if match is None or match[2] != token or not 0 < int(match[1]) < len(rows):
                raise ValueError("Reference cursor does not match the query or current results.")
            offset = int(match[1])
        end = offset + request.limit
        page = rows[offset:end]
        self._cached_page_keys = {
            row.key: row.record.key for row in page if row.key.source_id in _CACHED_NAMES and row.record is not None
        }
        self._managed_page = {row.key: row for row in page if row.managed_profile}
        self._page_records = {row.key: row.record for row in page if row.record is not None}
        candidates = tuple(row.candidate(names[row.key.source_id]) for row in page)
        return ReferenceSearchResult(candidates, f"{end}.{token}" if end < len(rows) else None, tuple(warnings))

    def _search_scope(self, source_id):
        from vibrational_finder.services.source_settings import source_id as identifier

        if source_id == ENABLED_REFERENCE_SOURCES:
            handles = (self._settings.catalog.enabled_handles(SignalKind.RAMAN)
                       if self._settings is not None else self.band_search_sources())
            return tuple((identifier(handle.name), handle.name) for handle in handles)
        self._require_source(source_id)
        fixed = {"user": "User Library", "project": "Project references", **_CACHED_NAMES}
        name = fixed[source_id] if source_id in fixed else self._settings.name_for(source_id)
        return ((source_id, name),)

    def native_record(self, key: ReferenceKey) -> CandidateRecord | None:
        """Native identity for existing project acceptance and export operations."""
        return self._page_records.get(key)

    def load_spectrum(self, record: CandidateRecord) -> ReferenceSpectrum:
        key = next((key for key, item in self._page_records.items() if item is record), None)
        if key is None or self._settings is None:
            raise ValueError("The reference is no longer on this page.")
        if key.source_id == "project":
            row = self._find_row(key)
            if row is None:
                raise ValueError("This project reference is no longer available.")
            return row.reference or ReferenceSpectrum(x=[], y=[], kind=record.kind, record=record,
                                                       band_set=row.band_set, card_payload=row.payload)
        source = self._settings.catalog.source(self._settings.name_for(key.source_id))
        return source.load_spectrum(record)

    def fetch(self, request: ReferenceFetchRequest) -> ReferenceFetchResult:
        row = self._find_row(request.key)
        return self._card(row, request) if row is not None else ReferenceFetchResult("not_found")

    @staticmethod
    def user_key(card_id: str) -> ReferenceKey:
        return _key("user", card_id)

    @staticmethod
    def user_edit_target(card_id: str, payload: dict) -> ReferenceEditTarget:
        return ReferenceEditTarget(LocalReferenceCatalog.user_key(card_id), reference_revision(payload))

    def _editable_card(self, target: ReferenceEditTarget) -> tuple[str, dict]:
        if not isinstance(target, ReferenceEditTarget) or not isinstance(target.key, ReferenceKey) or target.key.source_id != "user":
            raise ValueError("Only cards in the Raman User Library can be edited.")
        for card_id, payload in self._store.cards(migrate=False).items():
            checkpoint()
            if _key("user", card_id) != target.key:
                continue
            if spectrum_kind(payload.get("kind") or (payload.get("metadata") or {}).get("method")) is not SignalKind.RAMAN:
                break
            if reference_revision(payload) != target.revision:
                raise ValueError("This reference changed in another editor. Reopen it before saving.")
            return card_id, payload
        raise ValueError("This reference no longer exists in the user library.")

    def open_user_edit(self, target: ReferenceEditTarget) -> ReferenceEditSnapshot:
        _, payload = self._editable_card(target)
        return ReferenceEditSnapshot(target, json.dumps(payload, ensure_ascii=False, allow_nan=False))

    def save_user_card(self, payload: dict, target: ReferenceEditTarget | None = None) -> ReferenceCandidate:
        """Commit a new card or replace the specified revision without changing its ID."""
        validate_reference_card(payload)
        if spectrum_kind(payload.get("kind") or (payload.get("metadata") or {}).get("method")) is not SignalKind.RAMAN:
            raise ValueError("Only Raman reference cards can be imported.")
        # Derive the revision and summary before a write, not after publication.
        summary = _user_row("", payload).candidate("User Library")
        if target is not None:
            native_id, _ = self._editable_card(target)
            self._store.save(payload, card_id=native_id, expected_revision=target.revision)
            return replace(summary, key=target.key)
        checkpoint()
        return replace(summary, key=_key("user", self._store.save(payload, migrate=False)))

    def add_user_card(self, payload: dict) -> ReferenceCandidate:
        return self.save_user_card(payload)

    def export_card(
        self, selection: ReferenceCandidate, destination: Path, *, encode: Callable[[bytes], bytes] | None = None,
    ) -> None:
        """Export the selected native payload or its locally available measurement and bands."""
        if destination.resolve() == self._store.path.resolve():
            raise ValueError("Choose an export path outside the User Library store.")
        row = self._find_row(selection.key)
        if row is None or row.revision != selection.revision:
            raise ValueError("The selected reference revision is no longer available.")
        payload = row.payload if row.payload is not None else self._portable_record(row)
        checkpoint()
        if encode is None:
            write_reference_card(destination, payload, overwrite=False)
        else:
            write_reference_with_codec(destination, payload, encode)

    def _find_row(self, key: ReferenceKey) -> _Row | None:
        source_id = key.source_id
        self._require_source(source_id)
        if not isinstance(key.entry_id, str) or not re.fullmatch(r"[0-9a-f]{64}", key.entry_id):
            return None
        if key in self._managed_page:
            return self._managed_page[key]
        native_key = self._cached_page_keys.get(key)
        if native_key is not None:
            source = self._cached_source(source_id)
            record = source.reference_cache.find_record(native_key, source=source.name)
            if record is None or record.kind is SignalKind.FTIR:
                return None
            return _Row(key, record.name, record.formula, record.entry_id, record=record)
        for row in self._rows(source_id):
            checkpoint()
            if row.key == key:
                return row
        return None

    def _portable_record(self, row: _Row) -> dict:
        from vibrational_finder.models import CompoundCandidate
        from vibrational_finder.reference_export_work import reference_export_payload

        record = row.record
        if record is None:
            raise ValueError("No reference record to export.")
        reference, band_set = row.reference, row.band_set
        if row.key.source_id in _CACHED_NAMES:
            source = self._cached_source(row.key.source_id)
            if row.has_profiles:
                reference = source.load_spectrum(record)
                if (len(reference.x) < 2 or len(reference.x) != len(reference.y)
                        or any(not isfinite(value) for axis in (reference.x, reference.y) for value in axis)):
                    raise ValueError("The indexed profile has invalid samples.")
            band_set = reference.band_set if reference is not None else source.reference_cache.load_band_set(
                record.key, source.band_recipe_version,
            )
        elif row.managed_profile:
            reference, band_set, _ = self._managed_reference(row, True)
        return reference_export_payload(CompoundCandidate(
            key=record.key, source=record.source, entry_id=record.entry_id, name=record.name,
            formula=record.formula, kind=record.kind, metadata=record.metadata,
            reference=reference, band_set=band_set,
        ))

    def _require_source(self, source_id: str) -> None:
        if source_id not in _LOCAL_IDS:
            if self._settings is None:
                raise ValueError("Unsupported local reference source.")
            self._settings.name_for(source_id)

    def _rows(self, source_id: str, *, query: SourceQuery | None = None) -> Iterator[_Row]:
        if source_id == "user":
            for native_id, payload in self._store.cards(migrate=False).items():
                metadata = payload.get("metadata") or {}
                if spectrum_kind(payload.get("kind") or metadata.get("method")) is SignalKind.RAMAN:
                    yield _user_row(native_id, payload)
        elif source_id == "project":
            yield from self._project_rows()
        elif source_id in _CACHED_NAMES:
            source = self._cached_source(source_id)
            for record in source.search(query or SourceQuery(kind=SignalKind.RAMAN), limit=-1):
                yield _Row(_key(source_id, record.key), record.name, record.formula, record.entry_id, record=record)
        else:
            source = self._settings.catalog.source(self._settings.name_for(source_id))
            for record in source.search(query or SourceQuery(kind=SignalKind.RAMAN)):
                checkpoint()
                if record.kind in (SignalKind.UNKNOWN, SignalKind.RAMAN):
                    yield _Row(_key(source_id, record.key), record.name, record.formula, record.entry_id,
                               record=record, managed_profile=True)

    def _project_rows(self) -> tuple[_Row, ...]:
        from itertools import chain

        if self._project is None:
            return ()
        rows = {}

        def remember(record, reference=None, payload=None, band_set=None):
            if record.kind is SignalKind.FTIR:
                return
            key = _key("project", record.key)
            old = rows.get(key)
            if band_set is None and reference is not None:
                band_set = reference.band_set
            rows[key] = _Row(key, record.name, record.formula, payload=payload or (old.payload if old else None),
                             record=record, reference=reference or (old.reference if old else None),
                             band_set=band_set or (old.band_set if old else None))

        for record in self._project.reference_records:
            remember(record)
        for reference in self._project.reference_spectra:
            if reference.record is not None:
                remember(reference.record, reference, reference.card_payload)
        selected = chain.from_iterable(state.selected_results for state in self._project.profile_states.values())
        for match in chain(self._project.working_references, selected):
            candidate = match.candidate
            remember(candidate, candidate.reference, candidate.card_payload, candidate.band_set)
        return tuple(rows.values())

    def _cached_source(self, source_id: str) -> RruffSource | RodSource:
        if source_id == "rruff":
            from vibrational_finder.services.rruff_source import RruffSource

            return RruffSource(self._root / source_id, read_only=True)
        from vibrational_finder.services.rod_source import RodSource

        return RodSource(self._root / source_id, read_only=True)

    def _card(self, row: _Row, request: ReferenceFetchRequest) -> ReferenceFetchResult:
        revision = row.revision
        if request.expected_revision is not None and request.expected_revision != revision:
            return ReferenceFetchResult("revision_unavailable")
        if row.payload is not None:
            return ReferenceFetchResult("found", snapshot_reference_payload(
                row.payload, row.key, include_profile_samples=request.include_profile_samples, revision=revision,
            ))
        if row.record is None:
            return ReferenceFetchResult("not_found")
        reference = row.reference
        band_set = row.band_set
        warnings = ()
        if row.key.source_id in _CACHED_NAMES:
            source = self._cached_source(row.key.source_id)
            if row.has_profiles and request.include_profile_samples:
                try:
                    reference = source.load_spectrum(row.record)
                    if not reference.x or not reference.y:
                        reference = None
                        warnings = ("The locally indexed profile has no samples.",)
                except (OSError, KeyError, ValueError, BadZipFile, RuntimeError):
                    warnings = ("The locally indexed profile could not be read.",)
            band_set = reference.band_set if reference is not None else source.reference_cache.load_band_set(
                row.record.key, source.band_recipe_version,
            )
        elif row.managed_profile:
            reference, band_set, warnings = self._managed_reference(row, request.include_profile_samples)
        if reference is not None and reference.card_payload is not None:
            return ReferenceFetchResult("found", snapshot_reference_payload(
                reference.card_payload, row.key, include_profile_samples=request.include_profile_samples, revision=revision,
            ), warnings)
        try:
            card = snapshot_reference_record(
                row.key, row.record, reference=reference, band_set=band_set, has_profile=row.has_profiles,
                include_profile_samples=request.include_profile_samples and not warnings,
            )
        except ValueError:
            if (row.key.source_id not in _CACHED_NAMES and not row.managed_profile
                    or not request.include_profile_samples or reference is None):
                raise
            card = snapshot_reference_record(
                row.key, row.record, band_set=band_set, has_profile=row.has_profiles, include_profile_samples=False,
            )
            warnings += ("The locally indexed profile contains invalid samples.",)
        return ReferenceFetchResult("found", card, warnings)

    def _managed_reference(self, row, include_samples):
        source = self._settings.catalog.source(self._settings.name_for(row.key.source_id))
        record = row.record
        reference = None
        warnings = ()
        if include_samples and hasattr(source, "load_spectrum"):
            try:
                reference = source.load_spectrum(record)
            except (OSError, ValueError, KeyError, BadZipFile, RuntimeError):
                warnings = ("The connected reference profile could not be read.",)
        if reference is not None:
            return reference, reference.band_set, warnings
        cache = getattr(source, "reference_cache", None) if getattr(source, "band_recipe_version", "") else None
        bands = cache.load_band_set(record.key, source.band_recipe_version) if cache is not None else None
        return None, bands, warnings
