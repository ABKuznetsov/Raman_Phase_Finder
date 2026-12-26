"""Detached inputs and outputs for the phase-subtraction worker."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from math import isfinite

from vibrational_finder.core.models import MatchScore
from vibrational_finder.core.phase_fit import GAUSSIAN_ID, GAUSSIAN_VERSION, PhaseFitResult
from vibrational_finder.core.task_runtime import run_core_task
from vibrational_finder.models import ObservedSpectrum, VibrationalMatchResult
from vibrational_finder.plugins import PEAK_SHAPE, get_registry
from vibrational_finder.services import phase_deconvolution


@dataclass(frozen=True, slots=True)
class PhaseFitKey:
    spectrum_id: str
    revision: int
    phases: tuple[tuple[str, float, tuple[tuple[float, str, str, str], ...], int | None], ...]
    peak_shape_id: str = GAUSSIAN_ID
    peak_shape_version: str = GAUSSIAN_VERSION


def phase_fit_key(
    spectrum: ObservedSpectrum, revision: int, selected: Sequence[VibrationalMatchResult],
    *, peak_shape_id: str = GAUSSIAN_ID, peak_shape_version: str = GAUSSIAN_VERSION,
) -> PhaseFitKey:
    phases = []
    for result in selected:
        bands, reference = phase_deconvolution.phase_reference_input(result)
        # Only these fields affect the fit and its labels. Profile-only references
        # are immutable once accepted; replacing one changes its identity.
        labels = tuple((band.position, band.mode, band.symmetry, band.assignment)
                       for band in bands if isfinite(band.position))
        phases.append((result.candidate.key, result.score.x_shift, labels, id(reference) if reference is not None else None))
    return PhaseFitKey(spectrum.id, revision, tuple(phases), peak_shape_id, peak_shape_version)


@dataclass(frozen=True, slots=True)
class PhaseFitRequest:
    key: PhaseFitKey
    spectrum: ObservedSpectrum
    selected: tuple[VibrationalMatchResult, ...]

    @classmethod
    def snapshot(cls, key: PhaseFitKey, spectrum: ObservedSpectrum,
                 selected: Sequence[VibrationalMatchResult]) -> PhaseFitRequest:
        inputs = []
        for result in selected:
            bands, reference = phase_deconvolution.phase_reference_input(result)
            if reference is not None and reference.x_unit == spectrum.x_unit:
                reference = replace(reference, x=list(reference.x), y=list(reference.y), band_set=None)
            else:
                reference = None
            inputs.append(VibrationalMatchResult(
                candidate=replace(result.candidate, reference=reference, band_set=None),
                score=MatchScore(x_shift=result.score.x_shift), reference_bands=[replace(band) for band in bands],
            ))
        return cls(key, replace(spectrum, x=list(spectrum.x), y=list(spectrum.y)), tuple(inputs))


@dataclass(frozen=True, slots=True)
class PhaseFitOutcome:
    request: PhaseFitRequest
    result: PhaseFitResult


class PhaseFitController:
    def __init__(self, apply: Callable[[PhaseFitOutcome], bool]) -> None:
        self.apply_if_current = apply

    def run(self, request: PhaseFitRequest) -> PhaseFitOutcome:
        key = request.key
        builtin = (key.peak_shape_id, key.peak_shape_version) == (GAUSSIAN_ID, GAUSSIAN_VERSION)
        return run_core_task(lambda: self._run(request, builtin=builtin))

    def _run(self, request: PhaseFitRequest, *, builtin: bool) -> PhaseFitOutcome:
        from vibrational_finder.plugins.installed_loader import approved_peak_shape

        references = phase_deconvolution.phase_reference_bands(request.spectrum, request.selected)
        key = request.key
        try:
            shape = get_registry().resolve(PEAK_SHAPE, key.peak_shape_id, version=key.peak_shape_version)
        except KeyError as exc:
            raise ValueError(f"Peak shape unavailable: {key.peak_shape_id} ({key.peak_shape_version})") from exc
        if not approved_peak_shape(shape):
            raise ValueError("Peak shape unavailable.")

        fit = None
        if references:
            args = (request.spectrum, references, set(references))
            if builtin:
                fit = phase_deconvolution.fit_known_phase_subtraction(*args)
            else:
                fit = phase_deconvolution.fit_known_phase_subtraction(*args, peak_shape=shape)
        return PhaseFitOutcome(request, PhaseFitResult(references, fit))
