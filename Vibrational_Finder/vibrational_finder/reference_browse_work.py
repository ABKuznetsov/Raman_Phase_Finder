"""Query reference metadata without reading reference spectra or touching widgets."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from vibrational_finder.core.models import CandidateRecord
from vibrational_finder.core.task_runtime import run_core_task
from vibrational_finder.plugin_api.data import (
    ReferenceCandidate, ReferenceFetchRequest, ReferenceFetchResult, ReferenceSearchRequest, ReferenceSearchResult,
)
from vibrational_finder.services.local_reference_catalog import LocalReferenceCatalog


@dataclass(frozen=True, slots=True)
class ReferenceBrowseRequest:
    catalog: LocalReferenceCatalog
    source_id: str
    query: ReferenceSearchRequest


@dataclass(frozen=True, slots=True)
class ReferenceBrowseOutcome:
    request: ReferenceBrowseRequest
    search: ReferenceSearchResult
    records: list[CandidateRecord]
    candidates: dict[str, ReferenceCandidate]


class ReferenceBrowseController:
    def __init__(self, apply: Callable[[ReferenceBrowseOutcome], bool]) -> None:
        self.apply_if_current = apply

    def run(self, request: ReferenceBrowseRequest) -> ReferenceBrowseOutcome:
        def browse():
            search = request.catalog.search(request.source_id, request.query)
            records = []
            candidates = {}
            for candidate in search.candidates:
                record = request.catalog.native_record(candidate.key)
                records.append(record)
                candidates[record.key] = candidate
            return ReferenceBrowseOutcome(request, search, records, candidates)

        return run_core_task(browse)


@dataclass(frozen=True, slots=True)
class ReferencePreviewRequest:
    catalog: LocalReferenceCatalog
    fetch: ReferenceFetchRequest


@dataclass(frozen=True, slots=True)
class ReferencePreviewOutcome:
    request: ReferencePreviewRequest
    result: ReferenceFetchResult


class ReferencePreviewController:
    def __init__(self, apply: Callable[[ReferencePreviewOutcome], bool]) -> None:
        self.apply_if_current = apply

    def run(self, request: ReferencePreviewRequest) -> ReferencePreviewOutcome:
        return run_core_task(lambda: ReferencePreviewOutcome(request, request.catalog.fetch(request.fetch)))
