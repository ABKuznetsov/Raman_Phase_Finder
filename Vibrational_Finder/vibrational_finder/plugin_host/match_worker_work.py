"""Run an approved local Match scorer on detached evidence, then publish once."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from threading import Event
from typing import TYPE_CHECKING

from vibrational_finder.cancellation import checkpoint, current_cancel_event
from vibrational_finder.core.models import SignalKind
from vibrational_finder.metadata import METHOD_VERSION
from vibrational_finder.plugin_api.analysis import MATCH_SLOT, MatchResult
from vibrational_finder.plugin_api.artifacts import (
    ArtifactPayload, BandsResult, MAX_SPECTRUM_POINTS, MAX_TEXT_CELL_CHARS, ScientificArtifact,
    SpectrumResult, TableColumn, TableResult, validate_artifacts,
)
from vibrational_finder.plugin_api.background import MethodRef, SpectrumView, normalize_parameters
from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.plugin_api.data import ReferenceCard, ReferenceFetchRequest, ReferenceSearchRequest
from vibrational_finder.plugin_host.background_history import background_input_digest, spectrum_view_for_background
from vibrational_finder.plugin_host.match_preparation import PreparedMatchInputs, ProcessingCall, prepare_match_inputs
from vibrational_finder.plugin_host.match_wire import MAX_MATCH_CARDS
from vibrational_finder.project_model import observed_by_id
from vibrational_finder.project_series import new_project_object_id
from vibrational_finder.services.local_reference_catalog import LocalReferenceCatalog
from vibrational_finder.services.reference_card_io import is_raman_shift_unit

if TYPE_CHECKING:
    from vibrational_finder.plugin_host.background_releases import BackgroundReleases, VerifiedBackgroundRelease
    from vibrational_finder.project_document import ProjectDocument


_CAPTURE_SPECTRUM = MethodRef("raman", "raman.artifacts.capture-spectrum", METHOD_VERSION, None)


@dataclass(frozen=True, slots=True)
class MatchWorkerRequest:
    generation: object = field(repr=False)
    revision: int
    spectrum_id: str
    observed: SpectrumView
    input_digest: str
    method: MethodRef
    query: ReferenceSearchRequest
    source_id: str = "user"


@dataclass(frozen=True, slots=True)
class MatchWorkerOutcome:
    request: MatchWorkerRequest
    result: MatchResult
    artifacts: tuple[ScientificArtifact, ...]
    processing: tuple[ProcessingCall, ...]
    _cancel_event: Event | None = field(default=None, repr=False, compare=False)


def _check_query(source_id: str, query: ReferenceSearchRequest) -> None:
    if source_id != "user":
        raise ValueError("External Match can search the local User Library only.")
    if not isinstance(query, ReferenceSearchRequest) or query.cursor is not None:
        raise ValueError("External Match requires a fresh User Library query, not a results page.")


def _cards(catalog: LocalReferenceCatalog, request: MatchWorkerRequest) -> tuple[ReferenceCard, ...]:
    page = catalog.search(request.source_id, replace(request.query, limit=MAX_MATCH_CARDS + 1))
    if page.next_cursor is not None or len(page.candidates) > MAX_MATCH_CARDS:
        raise ValueError(f"Narrow the User Library query to at most {MAX_MATCH_CARDS} cards. No cards were scored.")
    if not page.candidates:
        raise ValueError("No User Library cards match this query.")
    cards = []
    for candidate in page.candidates:
        checkpoint()
        if candidate.key.source_id != request.source_id:
            raise ValueError("The local library returned a card outside the requested source.")
        fetched = catalog.fetch(ReferenceFetchRequest(candidate.key, candidate.revision, include_profile_samples=False))
        card = fetched.card
        if fetched.status != "found" or card is None or card.key != candidate.key or card.revision != candidate.revision:
            raise ValueError("A User Library card changed during the search. Run Match again.")
        if any(profile.spectrum is not None for profile in card.profiles):
            raise ValueError("External Match can receive line evidence but not reference profile samples.")
        cards.append(card)
    return tuple(cards)


def _bounded_cell(value: str | None) -> str | None:
    if value is not None and len(value) > MAX_TEXT_CELL_CHARS:
        return value[:MAX_TEXT_CELL_CHARS - 1] + "…"
    return value


def _ranking_table(result: MatchResult, cards: tuple[ReferenceCard, ...]) -> TableResult:
    by_key = {card.key: card for card in cards}

    def row(key, status, score=None, reason=None):
        card = by_key[key]
        return (_bounded_cell(card.name), _bounded_cell(card.formula), key.source_id, key.entry_id,
                card.revision, status, score, _bounded_cell(reason))

    ranked = {item.reference for item in result.matches}
    rows = (
        *(row(item.reference, "Scored", item.score) for item in result.matches),
        *(row(key, "Evaluated") for key in result.evaluated if key not in ranked),
        *(row(item.reference, "Skipped", reason=item.reason) for item in result.skipped),
    )
    return TableResult((
        TableColumn("name", "Reference card", "text"),
        TableColumn("formula", "Formula", "text"),
        TableColumn("source", "Source", "text"),
        TableColumn("entry", "Entry ID", "text"),
        TableColumn("revision", "Card revision", "text"),
        TableColumn("status", "Status", "text"),
        TableColumn("score", result.score_scale.metric, "number", result.score_scale.unit),
        TableColumn("reason", "Skip reason", "text"),
    ), rows)


def _make_artifacts(
    request: MatchWorkerRequest, prepared: PreparedMatchInputs, result: MatchResult, *,
    smoothed: bool, detected: bool,
) -> tuple[ScientificArtifact, ...]:
    recipe = iter(prepared.processing)
    corrected = prepared.baseline_corrected
    baseline = next(recipe) if corrected is not None else None
    smoothing = next(recipe) if smoothed else ProcessingCall(_CAPTURE_SPECTRUM)
    detection = next(recipe) if detected else None
    artifacts = []

    def append(kind: str, title: str, call: ProcessingCall, payload: ArtifactPayload, *, source: bool = False) -> None:
        artifacts.append(ScientificArtifact(
            ArtifactRef(kind, new_project_object_id("artifact")), title, call.method, payload,
            inputs=tuple(item.ref for item in artifacts), parameters=call.parameters,
            source_spectrum_id=request.spectrum_id if source else None,
            input_digest=request.input_digest if source else None,
        ))

    view = prepared.request.observed
    if baseline is not None and corrected is not None:
        append("spectrum", "Baseline-corrected spectrum for external Match", baseline, SpectrumResult(corrected), source=True)
    if smoothed or corrected is None:
        append("spectrum", "Spectrum supplied to external Match", smoothing, SpectrumResult(view), source=corrected is None)
    evidence = prepared.request.observed_bands if detection is not None else result.observed_bands
    if detection is not None or evidence:
        band_call = detection or ProcessingCall(request.method, prepared.request.parameters)
        append("bands", "Measured band evidence for external Match", band_call, BandsResult(
            tuple(item.band for item in evidence or ()), view.x_unit, view.y_unit,
        ))
    append("table", "External Match scores (not phase identifications)",
           ProcessingCall(request.method, prepared.request.parameters), _ranking_table(result, prepared.request.references))
    return tuple(artifacts)


class MatchWorkerWork:
    """Owner-thread request and publication, with cancellable detached worker execution."""

    def __init__(
        self, document: ProjectDocument, releases: BackgroundReleases, *, catalog: LocalReferenceCatalog | None = None,
    ) -> None:
        self.document = document
        self.releases = releases
        self._catalog = catalog

    def make_request(
        self, method: MethodRef, spectrum_id: str, query: ReferenceSearchRequest, *, source_id: str = "user",
    ) -> MatchWorkerRequest:
        _check_query(source_id, query)
        doc = self.document
        spectrum = observed_by_id(doc.state).get(spectrum_id)
        if spectrum is None or spectrum.kind is SignalKind.FTIR:
            raise ValueError("Select an experimental Raman spectrum first.")
        if not is_raman_shift_unit(spectrum.x_unit):
            raise ValueError("External Match requires measured Raman shift coordinates in cm⁻¹.")
        if len(spectrum.x) > MAX_SPECTRUM_POINTS or len(spectrum.y) > MAX_SPECTRUM_POINTS:
            raise ValueError(f"External Match supports at most {MAX_SPECTRUM_POINTS:,} spectral points.")
        view = spectrum_view_for_background(spectrum)
        return MatchWorkerRequest(doc._generation, doc.revision, spectrum_id, view, background_input_digest(view),
                                  method, query, source_id)

    def _resolve_scorer(self, method: MethodRef) -> VerifiedBackgroundRelease:
        release = self.releases.resolve(method)
        if release.spec.slot != MATCH_SLOT or release.spec.entrypoint is None:
            raise ValueError("The selected build does not provide this external Match method.")
        return release

    def run(self, request: MatchWorkerRequest) -> MatchWorkerOutcome:
        checkpoint()
        _check_query(request.source_id, request.query)
        scorer = self._resolve_scorer(request.method)
        recipe = scorer.spec.recipe
        baseline = recipe.baseline if recipe is not None else None
        smooth = recipe.smoothing if recipe is not None else None
        detect = recipe.band_detection if recipe is not None else None
        params = normalize_parameters(scorer.spec.parameters, {})
        cards = _cards(self._catalog if self._catalog is not None else LocalReferenceCatalog(), request)
        event = current_cancel_event.get()
        cancelled = event.is_set if event is not None else None
        prepared = prepare_match_inputs(
            request.observed, cards, releases=self.releases, parameters=params, cancelled=cancelled,
            generation=request.generation,
            baseline=ProcessingCall(baseline.method, baseline.parameters) if baseline is not None else None,
            smoothing=ProcessingCall(smooth.method, smooth.parameters) if smooth is not None else None,
            band_detection=ProcessingCall(detect.method, detect.parameters) if detect is not None else None,
        )
        scorer = self._resolve_scorer(request.method)
        result = self.releases.runner.match(scorer.source, prepared.request, entrypoint=scorer.spec.entrypoint,
                                            cancelled=cancelled)
        checkpoint()
        artifacts = _make_artifacts(request, prepared, result, smoothed=smooth is not None, detected=detect is not None)
        checkpoint()
        return MatchWorkerOutcome(request, result, artifacts, prepared.processing, event)

    def apply_if_current(self, outcome: MatchWorkerOutcome) -> bool:
        doc, request = self.document, outcome.request
        if (doc._generation is not request.generation or doc.revision != request.revision
                or (outcome._cancel_event is not None and outcome._cancel_event.is_set())):
            return False
        spectrum = observed_by_id(doc.state).get(request.spectrum_id)
        try:
            if (spectrum is None or spectrum.kind is SignalKind.FTIR
                    or background_input_digest(spectrum_view_for_background(spectrum)) != request.input_digest):
                return False
            self._resolve_scorer(request.method)
            for operation in outcome.processing:
                if operation.method.digest is not None:
                    self.releases.resolve(operation.method)
        except (OSError, ValueError, RecursionError):
            return False
        artifacts = validate_artifacts((*doc.state.artifacts, *outcome.artifacts))
        if outcome._cancel_event is not None and outcome._cancel_event.is_set():
            return False
        doc.state.artifacts = artifacts
        doc.mark_changed()
        return True
