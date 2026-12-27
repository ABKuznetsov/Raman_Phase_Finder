"""Commit and resolve scientific results on the project owner thread."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from hashlib import sha256
from itertools import chain

from vibrational_finder.core.models import CandidateRecord, SignalKind
from vibrational_finder.metadata import METHOD_VERSION
from vibrational_finder.models import CompoundCandidate, ObservedSpectrum, ReferenceSpectrum, SpectralBand
from vibrational_finder.plugin_api.artifacts import (
    MAX_ACCEPTED_PHASES, MAX_BANDS, MAX_REFERENCES, MAX_REFERENCE_BANDS,
    AcceptedPhaseSnapshot, AcceptedPhasesResult, ArtifactPayload, BandsResult, ReferenceLines,
    ReferenceSetResult, ScientificArtifact, SpectrumResult,
    validate_artifacts,
)
from vibrational_finder.plugin_api.background import MethodRef
from vibrational_finder.plugin_api.common import ArtifactRef, BandView
from vibrational_finder.plugin_api.data import ReferenceKey
from vibrational_finder.plugin_host.background_history import background_input_digest, spectrum_view_for_background
from vibrational_finder.project_document import ProjectDocument
from vibrational_finder.project_model import observed_by_id
from vibrational_finder.project_series import new_project_object_id
from vibrational_finder.services.reference_card_io import is_raman_shift_unit
from vibrational_finder.services.reference_card_snapshot import snapshot_reference_payload


_CAPTURE_SPECTRUM = MethodRef("raman", "raman.artifacts.capture-spectrum", METHOD_VERSION, None)
_CAPTURE_BANDS = MethodRef("raman", "raman.artifacts.capture-bands", METHOD_VERSION, None)
_CAPTURE_REFERENCES = MethodRef("raman", "raman.artifacts.capture-references", METHOD_VERSION, None)
_CAPTURE_ACCEPTED_PHASES = MethodRef("raman", "raman.artifacts.capture-accepted-phases", METHOD_VERSION, None)


def _reference_lines(
    record: CandidateRecord, reference: ReferenceSpectrum | None, saved_bands: Sequence[SpectralBand], *,
    preserve_saved: bool = False,
) -> ReferenceLines:
    label = (record.name or record.formula or "Unnamed reference")[:120]
    if not record.key or record.kind is SignalKind.FTIR or (
        reference is not None and reference.kind is SignalKind.FTIR
    ):
        raise ValueError(f"{label}: expected a Raman reference with a saved identity.")
    # Match and Gain use the same local-catalog identity. Never expose a
    # physical path that may form part of the native candidate key.
    key = ReferenceKey("project", sha256(record.key.encode("utf-8", "surrogatepass")).hexdigest())
    candidate = record if isinstance(record, CompoundCandidate) else None
    payload = (candidate.card_payload if candidate is not None else None) or (
        reference.card_payload if reference is not None else None
    )
    try:
        axis_known = (
            is_raman_shift_unit(reference.x_unit) if reference is not None
            else record.kind is SignalKind.RAMAN
        )
        if preserve_saved and reference is not None and (reference.x or reference.y) and not axis_known:
            raise ValueError("The accepted alignment did not use a known Raman-shift reference axis.")
        if payload is not None:
            if len(payload.get("bands") or ()) > MAX_BANDS:
                raise ValueError(f"A reference supports at most {MAX_BANDS:,} lines.")
            card = snapshot_reference_payload(payload, key, include_profile_samples=False)
            if card.bands and (
                not preserve_saved or not saved_bands
                or tuple(line.band.position for line in card.bands) == tuple(band.position for band in saved_bands)
            ):
                # When the saved positions are the card lines, keep the
                # original optional values rather than legacy zero placeholders.
                return ReferenceLines(key, record.name or card.name or "", record.formula or card.formula or "",
                                      tuple(line.band for line in card.bands))
        bands = saved_bands or (
            candidate.band_set.bands if candidate is not None and candidate.band_set is not None else ()
        ) or (reference.band_set.bands if reference is not None and reference.band_set is not None else ())
        if not bands:
            raise ValueError("No saved reference lines are available; profile-only cards cannot be captured.")
        if not axis_known:
            raise ValueError("The saved line axis is not known to be Raman shift in cm⁻¹.")
        if len(bands) > MAX_BANDS:
            raise ValueError(f"A reference supports at most {MAX_BANDS:,} lines.")
        # Legacy Raman-only band records without a trace use the host's cm⁻¹
        # convention. For attached traces, the original trace axis must agree.
        return ReferenceLines(key, record.name or "", record.formula or "", tuple(
            BandView(band.position, band.intensity, band.width or None, band.mode or None,
                     band.assignment or None, prominence=band.prominence or None,
                     confidence=band.confidence if band.confidence != 1.0 else None)
            for band in bands
        ))
    except ValueError as exc:
        raise ValueError(f"{label}: {exc}") from exc


def _bounded_lines(lines: Iterable[ReferenceLines]) -> Iterator[ReferenceLines]:
    total = 0
    for reference in lines:
        total += len(reference.bands)
        if total > MAX_REFERENCE_BANDS:
            raise ValueError(f"Capture supports at most {MAX_REFERENCE_BANDS:,} reference lines in total.")
        yield reference


class ScientificResultsController:
    """Keep immutable results and pass only requested, typed inputs to a method."""

    def __init__(self, document: ProjectDocument) -> None:
        self.document = document

    def results(self) -> tuple[ScientificArtifact, ...]:
        return self.document.state.artifacts

    def resolve(self, ref: ArtifactRef) -> ScientificArtifact:
        if not isinstance(ref, ArtifactRef):
            raise ValueError("A scientific result requires a typed reference.")
        for result in self.results():
            if result.ref == ref:
                return result
        raise ValueError("The requested result is unavailable or has a different type in this project.")

    def _active_measurement(self, spectrum_id: str) -> ObservedSpectrum:
        spectrum = observed_by_id(self.document.state).get(spectrum_id)
        if spectrum is None:
            raise ValueError("Select an experimental spectrum first.")
        return spectrum

    @staticmethod
    def _record(
        kind: str, title: str, method: MethodRef, payload: ArtifactPayload, *,
        inputs: tuple[ArtifactRef, ...] = (), source_spectrum_id: str | None = None,
        input_digest: str | None = None,
    ) -> ScientificArtifact:
        return ScientificArtifact(
            ArtifactRef(kind, new_project_object_id("artifact")), title, method, payload,
            inputs=inputs, source_spectrum_id=source_spectrum_id, input_digest=input_digest,
        )

    def _store(self, *items: ScientificArtifact) -> None:
        results = validate_artifacts((*self.results(), *items))
        self.document.state.artifacts = results
        self.document.mark_changed()

    def capture_spectrum(self, spectrum_id: str) -> ArtifactRef:
        spectrum = self._active_measurement(spectrum_id)
        view = spectrum_view_for_background(spectrum)
        item = self._record(
            "spectrum", "Spectrum snapshot", _CAPTURE_SPECTRUM, SpectrumResult(view),
            source_spectrum_id=spectrum.id, input_digest=background_input_digest(view),
        )
        self._store(item)
        return item.ref

    def capture_bands(self, spectrum_id: str) -> ArtifactRef:
        spectrum = self._active_measurement(spectrum_id)
        bands = self.document.state.sample_bands.get(spectrum_id)
        if bands is None:
            raise ValueError("Apply measured bands to this spectrum first.")
        view = spectrum_view_for_background(spectrum)
        # A stored band intensity can be relative; do not infer its units from the trace.
        payload = BandsResult(
            tuple(BandView(
                position=band.position, intensity=band.intensity, width=band.width, mode=band.mode or None,
                vibration=band.assignment or None, prominence=band.prominence, confidence=band.confidence,
            ) for band in bands),
            x_unit=view.x_unit, y_unit="",
        )
        item = self._record(
            "bands", "Measured bands snapshot", _CAPTURE_BANDS, payload,
            source_spectrum_id=spectrum.id, input_digest=background_input_digest(view),
        )
        self._store(item)
        return item.ref

    def can_capture_references(self, spectrum_id: str | None = None) -> bool:
        state = self.document.state
        profile = state.profile_states.get(spectrum_id) if spectrum_id is not None else None
        return bool(
            (profile is not None and (profile.results or profile.residual_results))
            or state.working_references or state.reference_records or state.reference_spectra
        )

    def can_capture_accepted_phases(self, spectrum_id: str) -> bool:
        profile = self.document.state.profile_states.get(spectrum_id)
        return bool(profile is not None and profile.selected_results)

    def _reference_rows(
        self, spectrum_id: str | None,
    ) -> Iterator[tuple[CandidateRecord, ReferenceSpectrum | None, Sequence[SpectralBand]]]:
        state = self.document.state
        profile = state.profile_states.get(spectrum_id) if spectrum_id is not None else None
        shortlisted = chain(profile.residual_results, profile.results) if profile is not None else ()
        if state.working_references or (profile is not None and (profile.results or profile.residual_results)):
            for match in chain(shortlisted, state.working_references):
                yield match.candidate, match.candidate.reference, match.reference_bands
            return

        # A project may contain embedded cards without any prior native Match.
        # These are already local; do not query or hydrate from a source.
        for reference in state.reference_spectra:
            if reference.record is None:
                label = (reference.name or "Unnamed reference")[:120]
                raise ValueError(f"{label}: the embedded reference has no saved candidate identity.")
            yield reference.record, reference, ()
        for record in state.reference_records:
            yield record, record.reference if isinstance(record, CompoundCandidate) else None, ()

    def capture_references(self, spectrum_id: str | None = None) -> ArtifactRef:
        """Freeze materialized candidate and working lines without doing a search."""
        spectrum = self._active_measurement(spectrum_id) if spectrum_id is not None else None
        candidates = {}
        for record, reference, bands in self._reference_rows(spectrum_id):
            candidates.setdefault(record.key, (record, reference, bands))
            if len(candidates) > MAX_REFERENCES:
                raise ValueError(f"Capture supports at most {MAX_REFERENCES} references. Narrow the candidate set first.")
        if not candidates:
            raise ValueError("Add references to the working set or open a project with saved reference cards first.")
        result = ReferenceSetResult(tuple(_bounded_lines(_reference_lines(*row) for row in candidates.values())))
        provenance = {}
        if spectrum is not None:
            provenance = {"source_spectrum_id": spectrum.id,
                          "input_digest": background_input_digest(spectrum_view_for_background(spectrum))}
        item = self._record("references", "Reference lines snapshot", _CAPTURE_REFERENCES, result, **provenance)
        self._store(item)
        return item.ref

    def capture_accepted_phases(self, spectrum_id: str) -> ArtifactRef:
        """Freeze explicit acceptances and their shifts for one measurement."""
        spectrum = self._active_measurement(spectrum_id)
        if spectrum.kind is not SignalKind.RAMAN or not is_raman_shift_unit(spectrum.x_unit):
            raise ValueError("Accepted phase capture requires a measured Raman-shift axis in cm⁻¹.")
        profile = self.document.state.profile_states.get(spectrum_id)
        if profile is None or not profile.selected_results:
            raise ValueError("Manually accept at least one phase for this measurement first.")
        if len(profile.selected_results) > MAX_ACCEPTED_PHASES:
            raise ValueError(f"Capture supports at most {MAX_ACCEPTED_PHASES} accepted phases.")
        selected = tuple(profile.selected_results)
        lines = _bounded_lines(
            _reference_lines(match.candidate, match.candidate.reference, match.reference_bands, preserve_saved=True)
            for match in selected
        )
        result = AcceptedPhasesResult(tuple(
            AcceptedPhaseSnapshot(reference, match.score.x_shift)
            for reference, match in zip(lines, selected, strict=True)
        ))
        item = self._record(
            "accepted_phases", "Accepted phases snapshot", _CAPTURE_ACCEPTED_PHASES, result,
            source_spectrum_id=spectrum.id, input_digest=background_input_digest(spectrum_view_for_background(spectrum)),
        )
        self._store(item)
        return item.ref

    def prepare_summary(self, source: ScientificArtifact) -> tuple[ScientificArtifact, ScientificArtifact]:
        from vibrational_finder.services.core_intensity_summary import INTENSITY_SUMMARY, summarize_saved_spectrum

        from vibrational_finder.core.incremental_processing import ProcessingStep

        if not isinstance(source.payload, SpectrumResult):
            raise ValueError("Select a saved spectrum for the intensity summary.")
        step = ProcessingStep(self.document._generation)
        return step.evaluate(
            "intensity_summary", INTENSITY_SUMMARY, source.payload.spectrum, "spectrum",
            {"source": source.ref.id}, lambda: summarize_saved_spectrum(source, INTENSITY_SUMMARY),
        )

    def save_summary(self, outputs: tuple[ScientificArtifact, ScientificArtifact]) -> tuple[ArtifactRef, ArtifactRef]:
        from vibrational_finder.cancellation import checkpoint

        checkpoint()
        # A repeated request for the same immutable snapshot selects the original run.
        if not all(item in self.results() for item in outputs):
            self._store(*outputs)
        return outputs[0].ref, outputs[1].ref

    def summarize_spectrum(self, ref: ArtifactRef) -> tuple[ArtifactRef, ArtifactRef]:
        return self.save_summary(self.prepare_summary(self.resolve(ref)))
