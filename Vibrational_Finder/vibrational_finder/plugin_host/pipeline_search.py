"""Match and Gain over explicitly selected, detached workflow artifacts."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace

from vibrational_finder.cancellation import checkpoint, current_cancel_event
from vibrational_finder.plugin_api.analysis import (
    GAIN_SLOT, MATCH_SLOT, CoordinateRange, EvidenceBand, GainEvidence, GainRequest, GainResult,
    MatchRequest, MatchResult, SkippedReference,
)
from vibrational_finder.plugin_api.artifacts import (
    MAX_BANDS, MAX_REFERENCES, AcceptedPhasesResult, ArtifactDiagnostics, BandsResult, ReferenceSetResult,
    ScientificArtifact, SpectrumResult, TableColumn, TableResult, validate_artifact_parameters,
)
from vibrational_finder.plugin_api.background import MethodRef, SpectrumView, normalize_parameters
from vibrational_finder.plugin_api.common import BandView, Parameters
from vibrational_finder.plugin_host.analysis_dispatch import AnalysisDispatcher, AnalysisMethod
from vibrational_finder.plugin_host.background_releases import BackgroundMethodSpec, BackgroundReleases
from vibrational_finder.plugin_host.pipeline_native_search import (
    NATIVE_GAIN_METHOD, NATIVE_MATCH_METHOD, native_gain, native_match,
    normalize_native_gain_parameters, normalize_native_match_parameters,
)
from vibrational_finder.plugin_host.pipeline_processing import ProcessingPipelineResult


NATIVE_SEARCH_METHODS = {MATCH_SLOT: NATIVE_MATCH_METHOD, GAIN_SLOT: NATIVE_GAIN_METHOD}
SEARCH_SLOTS = frozenset(NATIVE_SEARCH_METHODS)
_LIMIT = "result_limit"
_CORRECTED = "background_corrected"


def _match_evidence(view: SpectrumView, bands: BandsResult, *, native: bool) -> tuple[EvidenceBand, ...]:
    from vibrational_finder.services.reference_card_io import is_raman_shift_unit

    if not is_raman_shift_unit(bands.x_unit):
        raise ValueError("Match needs measured bands in Raman-shift units (cm⁻¹).")
    lo, hi = min(view.x), max(view.x)
    # Do not expose normalized heights to a worker as measured intensity.
    # The stock strong-peak penalty only compares prominence within this set,
    # so it can also use its own detector's relative values.
    same_units = bands.y_unit == view.y_unit
    return tuple(EvidenceBand(
        f"measured-{i}", band if same_units else replace(band, intensity=None, prominence=None),
        confidence=band.confidence, prominence=band.prominence if same_units or native else None,
    ) for i, band in enumerate(bands.bands) if lo <= band.position <= hi)


def _gain_evidence(view: SpectrumView, accepted: AcceptedPhasesResult, *, corrected: bool) -> GainEvidence:
    from vibrational_finder.models import ObservedSpectrum, SignalKind, SpectralBand
    from vibrational_finder.raman_gain import gain_band_is_strong
    from vibrational_finder.services.phase_deconvolution import retained_raman_evidence

    if not accepted.phases:
        raise ValueError("Gain requires at least one phase already accepted by the user.")
    phases = {
        phase.reference.key: tuple(SpectralBand(
            position=band.position + phase.shift, intensity=1.0, width=band.width or 0.0,
        ) for band in phase.reference.bands)
        for phase in accepted.phases
    }
    observed = ObservedSpectrum(list(view.x), list(view.y), kind=SignalKind.RAMAN,
                                x_unit="cm-1", y_unit=view.y_unit)
    remaining, window = retained_raman_evidence(observed, phases, background_corrected=corrected)
    checkpoint()
    strong = tuple(EvidenceBand(
        f"remaining-{i}", BandView(band.position, width=band.width),
        confidence=band.confidence, prominence=band.prominence,
    ) for i, band in enumerate(remaining) if gain_band_is_strong(band) and window.includes(band.position))
    if max(len(strong), len(window.masked)) > MAX_BANDS:
        raise ValueError(f"Gain supports at most {MAX_BANDS:,} bands or masks. Crop the spectrum first.")
    return GainEvidence(view.x_unit, view.y_unit, strong,
                        CoordinateRange(*window.measured) if window.measured is not None else None,
                        tuple(CoordinateRange(*limits) for limits in window.masked))


def _bounded_text(value: str, limit: int = 512) -> str:
    return value.encode("utf-8", "replace").decode("utf-8").replace("\0", "")[:limit].strip()


def _ranking(references: ReferenceSetResult, result: MatchResult | GainResult, *, score_only: bool):
    by_key = {card.key: card for card in references.references}
    gain = isinstance(result, GainResult)
    matches = tuple(row.match for row in result.candidates) if gain else result.matches
    ranked = {item.reference for item in matches}
    columns = (
        TableColumn("name", "Reference card", "text"), TableColumn("formula", "Formula", "text"),
        TableColumn("source", "Source", "text"), TableColumn("entry", "Entry ID", "text"),
        TableColumn("status", "Status", "text"),
        TableColumn("score", _bounded_text(result.score_scale.metric, 256) or "Score", "number",
                    _bounded_text(result.score_scale.unit, 128)),
        TableColumn("shift", "Shift", "number", "cm⁻¹"), TableColumn("pairs", "Paired bands", "number"),
        TableColumn("masked", "Masked reference bands", "number"),
        TableColumn("unexplained", "Unexplained measured bands", "number"),
        TableColumn("reason", "Skip reason", "text"),
    )

    def row(key, status, score=None, shift=None, pairs=None, masked=None, unexplained=None, reason=None):
        card = by_key[key]
        return (card.name, card.formula, key.source_id, key.entry_id, status, score, shift, pairs, masked,
                unexplained, reason)

    rows = [row(item.reference, "Ranked", item.score, None if score_only else item.shift,
                None if score_only else len(item.pairs),
                len(result.candidates[i].masked_reference_indices) if gain else None,
                len(result.candidates[i].unexplained_evidence_ids) if gain else None)
            for i, item in enumerate(matches)]
    rows.extend(row(key, "Evaluated") for key in result.evaluated if key not in ranked)
    rows.extend(row(item.reference, "Skipped", reason=_bounded_text(item.reason)) for item in result.skipped)
    return TableResult(columns, tuple(rows)), ReferenceSetResult(tuple(by_key[item.reference] for item in matches))


@dataclass(frozen=True, slots=True)
class SearchPipelineMethod:
    slot: str
    method: MethodRef
    label: str
    provider: BackgroundMethodSpec | AnalysisMethod | None = None

    @property
    def inputs(self) -> dict[str, str]:
        if self.slot == MATCH_SLOT:
            return {"spectrum": "spectrum", "bands": "bands", "references": "references"}
        return {"spectrum": "spectrum", "accepted": "accepted_phases", "references": "references"}

    @property
    def outputs(self) -> dict[str, str]:
        return {"ranking": "table", "candidates": "references"}

    def normalize(self, parameters: Parameters) -> Parameters:
        values = dict(validate_artifact_parameters(parameters))
        limit = values.pop(_LIMIT, 64)
        if type(limit) is not int or not 1 <= limit <= MAX_REFERENCES:
            raise ValueError(f"{_LIMIT} must be an integer between 1 and {MAX_REFERENCES}.")
        host = {_LIMIT: limit}
        if self.slot == GAIN_SLOT:
            corrected = values.pop(_CORRECTED, False)
            if type(corrected) is not bool:
                raise ValueError(f"{_CORRECTED} must be true or false.")
            host[_CORRECTED] = corrected
        if self.provider is not None:
            if any(parameter.id in host for parameter in self.provider.parameters):
                raise ValueError("The method uses a reserved workflow parameter name.")
            normalized = normalize_parameters(self.provider.parameters, values)
        elif self.slot == MATCH_SLOT:
            normalized = normalize_native_match_parameters(values)
        else:
            normalized = normalize_native_gain_parameters(values)
        return validate_artifact_parameters({**normalized, **host})

    def execute(
        self, bindings: Mapping[str, ScientificArtifact], parameters: Parameters,
        releases: BackgroundReleases, analysis: AnalysisDispatcher,
    ) -> ProcessingPipelineResult:
        from vibrational_finder.services.reference_card_io import is_raman_shift_unit

        spectrum, references = bindings["spectrum"].payload, bindings["references"].payload
        if not isinstance(spectrum, SpectrumResult) or not isinstance(references, ReferenceSetResult):
            raise ValueError("Select a saved spectrum and reference line set.")
        view = spectrum.spectrum
        if not is_raman_shift_unit(view.x_unit):
            raise ValueError("Workflow Match and Gain need a Raman-shift spectrum (cm⁻¹).")
        options = self.normalize(parameters)
        method_options = dict(options)
        limit = method_options.pop(_LIMIT)
        cards = tuple(card.to_card() for card in references.references)
        notes = []
        score_only = False
        if self.slot == MATCH_SLOT:
            bands = bindings["bands"].payload
            if not isinstance(bands, BandsResult):
                raise ValueError("Select saved measured bands or a detector step as Match evidence.")
            evidence = _match_evidence(view, bands, native=self.provider is None)
            request = MatchRequest(view, cards, method_options, evidence, limit)
            if self.provider is None:
                result = native_match(request)
            else:
                worker = releases.resolve(self.method)
                if worker.spec != self.provider or worker.spec.entrypoint is None:
                    raise ValueError("The selected Match worker is no longer available.")
                event = current_cancel_event.get()
                result = releases.runner.match(worker.source, request, entrypoint=worker.spec.entrypoint,
                                               cancelled=event.is_set if event is not None else None)
                score_only = True
                if worker.spec.recipe is not None:
                    notes.append("Workflow spectrum and bands replace the plugin's standalone preprocessing recipe.")
        else:
            accepted = bindings["accepted"].payload
            if not isinstance(accepted, AcceptedPhasesResult):
                raise ValueError("Gain needs saved, manually accepted phases, not Match candidates.")
            evidence = _gain_evidence(view, accepted, corrected=method_options.pop(_CORRECTED))
            accepted_keys = tuple(phase.reference.key for phase in accepted.phases)
            known = set(accepted_keys)
            # The desktop Gain contract also supplies only eligible candidates.
            # Do not let a plugin rank an accepted card and displace a new one.
            eligible = tuple(card for card in cards if card.key not in known)
            gain_request = GainRequest(evidence, accepted_keys, eligible, method_options, limit)
            result = (native_gain(gain_request) if self.provider is None else
                      analysis.run(self.provider, gain_request, for_desktop=True))
            result = replace(result, skipped=(*result.skipped, *(
                SkippedReference(card.key, "This reference is already accepted.") for card in cards if card.key in known
            )))
        checkpoint()
        ranking, shortlist = _ranking(references, result, score_only=score_only)
        notes.extend(note for text in result.diagnostics[:15] if (note := _bounded_text(text)))
        stage = "Match" if self.slot == MATCH_SLOT else "Gain"
        return ProcessingPipelineResult(
            (("ranking", f"{stage} ranking (not phase acceptance)", ranking),
             ("candidates", f"{stage} candidate reference lines", shortlist)), options,
            ArtifactDiagnostics(self.method.contribution_id, self.method.version, tuple(notes)),
        )
