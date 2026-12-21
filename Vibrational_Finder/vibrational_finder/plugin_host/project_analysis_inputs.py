"""Capture the active project's bounded scientific inputs for plugin previews."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from hashlib import sha256
from itertools import chain
from math import isfinite
from typing import TYPE_CHECKING

from vibrational_finder.core.gain_types import GainWindow
from vibrational_finder.core.models import SignalKind
from vibrational_finder.gain_work import GainEvidenceCache, GainInput, snapshot_gain
from vibrational_finder.models import ReferenceBandSet, VibrationalMatchResult
from vibrational_finder.plugin_api.analysis import (
    DECONVOLUTION_SLOT, GAIN_SLOT, QUANTIFICATION_SLOT, CoordinateRange, DeconvolutionRequest,
    EvidenceBand, GainEvidence, GainRequest, PhaseInput, QuantificationRequest,
)
from vibrational_finder.plugin_api.artifacts import MAX_BANDS, MAX_SPECTRUM_POINTS
from vibrational_finder.plugin_api.background import SpectrumView
from vibrational_finder.plugin_api.common import BandView, Parameters
from vibrational_finder.plugin_api.data import ReferenceCard, ReferenceKey
from vibrational_finder.services.phase_deconvolution import phase_reference_input
from vibrational_finder.services.reference_card_io import is_raman_shift_unit, reference_profiles
from vibrational_finder.services.reference_card_snapshot import snapshot_reference_payload, snapshot_reference_record

if TYPE_CHECKING:
    from vibrational_finder.models import ObservedSpectrum
    from vibrational_finder.profile_state import SpectrumProfileState
    from vibrational_finder.project_document import ProjectDocument


_MAX_ACCEPTED = 32
_MAX_SHORTLIST = 256
_MAX_CARD_PROFILES = 16
_MAX_CARD_SOURCES = 64
_MAX_REFERENCE_POINTS = 8 * MAX_SPECTRUM_POINTS
_MAX_REFERENCE_BANDS = 32 * MAX_BANDS


def _range(interval: tuple[float, float]) -> CoordinateRange:
    lower, upper = interval
    if not isfinite(lower) or not isfinite(upper) or lower > upper:
        raise ValueError("The prepared Gain evidence has an invalid coordinate range.")
    return CoordinateRange(float(lower), float(upper))


@dataclass(frozen=True, slots=True)
class ProjectAnalysisInput:
    """Owner-thread capture; request construction can run without the document."""

    slot: str
    spectrum_id: str
    observed: SpectrumView
    description: str
    phases: tuple[PhaseInput, ...] = ()
    candidates: tuple[ReferenceCard, ...] = ()
    _gain: GainInput | None = field(default=None, repr=False, compare=False)
    _accepted: tuple[ReferenceKey, ...] = ()

    def request(self, parameters: Parameters) -> GainRequest | DeconvolutionRequest | QuantificationRequest:
        if self.slot == GAIN_SLOT and self._gain is not None:
            evidence = GainEvidenceCache().prepare(self._gain)
            if not evidence.available:
                raise ValueError("Stable Gain evidence is unavailable for this measurement and its accepted phases.")
            if len(evidence.bands) > MAX_BANDS or len(evidence.window.masked) > MAX_BANDS:
                raise ValueError(f"Plugin Gain supports at most {MAX_BANDS:,} evidence bands and masked intervals.")
            # Built-in Gain assigns a placeholder intensity of 1, not a
            # measurement in the spectrum's y unit. Prominence is measured.
            bands = []
            for i, band in enumerate(evidence.bands, 1):
                if (not all(isfinite(value) for value in (band.position, band.width, band.prominence, band.confidence))
                        or band.width < 0 or band.prominence < 0 or not 0 <= band.confidence <= 1):
                    raise ValueError("The prepared Gain evidence has an invalid band.")
                bands.append(EvidenceBand(
                    f"gain-{i}",
                    BandView(float(band.position), width=float(band.width) if band.width else None,
                             mode=band.mode or None, vibration=band.assignment or None),
                    confidence=float(band.confidence), prominence=float(band.prominence),
                ))
            return GainRequest(GainEvidence(
                self.observed.x_unit, self.observed.y_unit, tuple(bands),
                _range(evidence.window.measured) if evidence.window.measured is not None else None,
                tuple(_range(limits) for limits in evidence.window.masked),
            ), self._accepted, self.candidates, parameters)
        if self.slot == DECONVOLUTION_SLOT:
            return DeconvolutionRequest(self.observed, self.phases, parameters,
                                        tuple(phase.reference.key for phase in self.phases))
        if self.slot == QUANTIFICATION_SLOT:
            # The stock fit does not prove that these exact cards, shifts and
            # grid were its inputs. Do not silently use it as calibration.
            return QuantificationRequest(self.observed, self.phases, parameters, deconvolution=None)
        raise ValueError("Unsupported project analysis preview.")


def _key(result: VibrationalMatchResult) -> ReferenceKey:
    # Same scope as the local project's reference catalog. Some native
    # candidate IDs contain absolute file paths, so do not pass them through.
    return ReferenceKey("project", sha256(result.candidate.key.encode("utf-8", "surrogatepass")).hexdigest())


@dataclass(slots=True)
class _ReferenceBudget:
    points: int = 0
    bands: int = 0

    def add_profile(self, x, y) -> None:
        count = max(len(x), len(y))
        if count > MAX_SPECTRUM_POINTS:
            raise ValueError(f"A reference profile exceeds the {MAX_SPECTRUM_POINTS:,}-point preview limit.")
        self.points += count
        if self.points > _MAX_REFERENCE_POINTS:
            raise ValueError(f"Reference profiles exceed the {_MAX_REFERENCE_POINTS:,}-point total preview limit.")

    def add_bands(self, count: int) -> None:
        if count > MAX_BANDS:
            raise ValueError(f"A reference card exceeds the {MAX_BANDS:,}-band preview limit.")
        self.bands += count
        if self.bands > _MAX_REFERENCE_BANDS:
            raise ValueError(f"Reference lines exceed the {_MAX_REFERENCE_BANDS:,}-band total preview limit.")


def _card(result: VibrationalMatchResult, budget: _ReferenceBudget, *, prefer_lines: bool = False) -> ReferenceCard:
    candidate = result.candidate
    reference = candidate.reference
    key = _key(result)
    payload = candidate.card_payload or (reference.card_payload if reference is not None else None)
    if payload is not None:
        profiles = reference_profiles(payload)
        if len(profiles) > _MAX_CARD_PROFILES or len(payload.get("sources") or ()) > _MAX_CARD_SOURCES:
            raise ValueError(
                f"A reference card exceeds the {_MAX_CARD_PROFILES}-profile or {_MAX_CARD_SOURCES}-source preview limit.",
            )
        native_bands = payload.get("bands") or ()
        budget.add_bands(len(native_bands))
        include_samples = not (prefer_lines and any(line.get("position_cm1") not in (None, "") for line in native_bands))
        if include_samples:
            for profile in profiles:
                budget.add_profile(profile.get("x") or (), profile.get("y") or ())
        return snapshot_reference_payload(payload, key, include_profile_samples=include_samples)

    bands, _ = phase_reference_input(result)
    if reference is not None and (len(reference.x) or len(reference.y)) and not is_raman_shift_unit(reference.x_unit):
        # Without a native card, these lines may have been extracted on the
        # profile's original axis. Do not relabel them as Raman shifts.
        bands = ()
    budget.add_bands(len(bands))
    include_samples = not (prefer_lines and bands)
    if reference is not None and include_samples:
        budget.add_profile(reference.x, reference.y)
    # Match stores the unshifted bands it used; the phase's shift is passed
    # separately. Never use the normalized or already-shifted overlay curve.
    existing = candidate.band_set or (reference.band_set if reference is not None else None)
    band_set = replace(existing, bands=list(bands)) if existing is not None else ReferenceBandSet(bands=list(bands))
    return snapshot_reference_record(key, candidate, reference=reference, band_set=band_set,
                                     include_profile_samples=include_samples)


def _phase(result: VibrationalMatchResult, budget: _ReferenceBudget) -> PhaseInput:
    card = _card(result, budget)
    reference = result.candidate.reference
    profile_id = None
    if (reference is not None and is_raman_shift_unit(reference.x_unit)
            and 0 < len(reference.x) == len(reference.y) <= MAX_SPECTRUM_POINTS):
        x, y = tuple(reference.x), tuple(reference.y)
        matches = [profile.id for profile in card.profiles if profile.spectrum is not None
                   and profile.spectrum.x == x and profile.spectrum.y == y
                   and is_raman_shift_unit(profile.spectrum.x_unit)
                   and profile.spectrum.y_unit == reference.y_unit]
        if len(matches) == 1:
            profile_id = matches[0]
    if not _has_evidence(card):
        raise ValueError("An accepted phase has no locally available reference lines or profile samples.")
    shift = float(result.score.x_shift)
    if not isfinite(shift):
        raise ValueError("An accepted phase has an invalid alignment shift.")
    return PhaseInput(card, profile_id, shift)


def _has_evidence(card: ReferenceCard) -> bool:
    return bool(card.bands or any(profile.spectrum is not None for profile in card.profiles))


def _gain_snapshot(
    profile: SpectrumProfileState, spectrum: ObservedSpectrum, selected: tuple[VibrationalMatchResult, ...],
) -> GainInput:
    # This built-in preparation operates in Raman shifts. Equivalent unit
    # spellings need no numerical conversion; keep the original spelling in
    # the public request. A profile fallback is usable only on this axis.
    saved = profile.saved_gain
    if saved is not None and (profile.spectrum is None or (
        profile.spectrum is not spectrum and (
            profile.spectrum.x != spectrum.x or profile.spectrum.y != spectrum.y
            or profile.spectrum.x_unit != spectrum.x_unit or profile.spectrum.y_unit != spectrum.y_unit
        )
    )):
        saved = None
    if saved is not None:
        if len(saved.bands) > MAX_BANDS or len(saved.window.masked) > MAX_BANDS:
            raise ValueError(f"Plugin Gain supports at most {MAX_BANDS:,} evidence bands and masked intervals.")
        saved = replace(saved, window=GainWindow(
            tuple(saved.window.measured) if saved.window.measured is not None else None,
            tuple(tuple(limits) for limits in saved.window.masked),
        ), matches={})

    # snapshot_gain copies the arrays and band records, but ordinarily keeps
    # the candidate metadata and reference links (used by the regular UI).
    # These are neither needed nor safe to retain across the owner boundary.
    gain_phases = []
    budget = _ReferenceBudget()
    for result in selected:
        bands, reference = phase_reference_input(result) if saved is None else ((), None)
        budget.add_bands(len(bands))
        if reference is not None:
            if is_raman_shift_unit(reference.x_unit):
                budget.add_profile(reference.x, reference.y)
                reference = replace(reference, source_path="", x_unit="cm-1", record=None, band_set=None, card_payload=None)
            else:
                reference = None
        gain_phases.append(VibrationalMatchResult(
            replace(result.candidate, reference=reference, band_set=None, card_payload=None, metadata={}),
            result.score, reference_bands=list(bands),
        ))
    snapshot = snapshot_gain(replace(profile, spectrum=replace(spectrum, source_path="", x_unit="cm-1"),
                                     selected_results=gain_phases, saved_gain=saved))
    if snapshot is None:
        raise ValueError("Accept at least one phase before previewing Gain.")
    return snapshot


def capture_project_analysis(document: ProjectDocument, slot: str) -> ProjectAnalysisInput:
    if slot not in {GAIN_SLOT, DECONVOLUTION_SLOT, QUANTIFICATION_SLOT}:
        raise ValueError("Unsupported project analysis preview.")
    spectrum = document.active_spectrum()
    if spectrum is None or spectrum.kind is not SignalKind.RAMAN:
        raise ValueError("Select a measured Raman spectrum for this preview.")
    if not 2 <= len(spectrum.x) == len(spectrum.y) <= MAX_SPECTRUM_POINTS:
        raise ValueError(f"Plugin analysis previews require 2 to {MAX_SPECTRUM_POINTS:,} paired measurement points.")
    observed = SpectrumView(tuple(spectrum.x), tuple(spectrum.y), spectrum.x_unit, spectrum.y_unit)
    profile = document.state.profile_states.get(spectrum.id)
    accepted = {result.candidate.key: result for result in profile.selected_results} if profile is not None else {}
    if len(accepted) > _MAX_ACCEPTED:
        raise ValueError(f"Plugin analysis previews support at most {_MAX_ACCEPTED} accepted phases.")
    if slot != DECONVOLUTION_SLOT and not accepted:
        label = "Gain" if slot == GAIN_SLOT else "quantification"
        raise ValueError(f"Accept at least one phase before previewing {label}.")
    if accepted and not is_raman_shift_unit(observed.x_unit):
        raise ValueError("Plugin previews with accepted phases require a measured Raman-shift axis in cm⁻¹.")
    budget = _ReferenceBudget()
    if slot == GAIN_SLOT and profile is not None:
        shortlist = {}
        for result in chain(profile.residual_results, profile.results):
            key = result.candidate.key
            if key not in accepted and key not in shortlist:
                shortlist[key] = result
                if len(shortlist) > _MAX_SHORTLIST:
                    raise ValueError(f"Plugin Gain supports up to {_MAX_SHORTLIST} shortlisted candidates. Narrow the search first.")
        candidates = tuple(card for result in shortlist.values()
                           if _has_evidence(card := _card(result, budget, prefer_lines=True)))
        if not candidates:
            raise ValueError("The active spectrum has no unaccepted shortlisted candidates with available reference data.")
        omitted = len(shortlist) - len(candidates)
        description = (f"Stable remaining band evidence after {len(accepted)} accepted phase(s); "
                       f"{len(candidates)} unaccepted candidate(s) from this spectrum's saved shortlist only. "
                       "Uses reference lines where available, with samples only for profile-only cards. "
                       "No source search is performed.")
        if omitted:
            description += f" {omitted} shortlisted candidate(s) have no available reference data."
        return ProjectAnalysisInput(slot, spectrum.id, observed, description, candidates=candidates,
                                    _gain=_gain_snapshot(profile, spectrum, tuple(accepted.values())),
                                    _accepted=tuple(_key(result) for result in accepted.values()))

    phases = tuple(_phase(result, budget) for result in accepted.values())
    description = f"The active measured spectrum and {len(phases)} manually accepted phase(s). "
    if slot == DECONVOLUTION_SLOT:
        description += "Request subtraction of all supplied phases." if phases else "Fit only; no phases will be subtracted."
    else:
        description += "No previous fit or calibration is supplied by the host."
    return ProjectAnalysisInput(slot, spectrum.id, observed, description, phases)
