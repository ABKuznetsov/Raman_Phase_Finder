from __future__ import annotations

from dataclasses import dataclass, field, replace

from vibrational_finder.core.gain_types import GainMatch, GainWindow, RamanPeakPriority
from vibrational_finder.core.models import CandidateRecord
from vibrational_finder.core.phase_fit import PhaseFitResult
from vibrational_finder.models import ObservedSpectrum, SpectralBand, VibrationalMatchResult
from vibrational_finder.processing_state import SpectrumProcessingState

@dataclass(frozen=True, slots=True)
class SavedGain:
    bands: tuple[SpectralBand, ...]
    window: GainWindow
    priority: RamanPeakPriority
    matches: dict[str, GainMatch] = field(default_factory=dict)
    ranked: bool = False
    available: bool = True


@dataclass
class SpectrumProfileState:
    spectrum: ObservedSpectrum | None = None
    results: list[VibrationalMatchResult] = field(default_factory=list)
    residual_results: list[VibrationalMatchResult] = field(default_factory=list)
    browse_records: list[CandidateRecord] = field(default_factory=list)
    selected_results: list[VibrationalMatchResult] = field(default_factory=list)
    visible_selected_candidate_keys: set[str] = field(default_factory=set)
    cumulative_unassigned_bands: list[SpectralBand] = field(default_factory=list)
    processing: SpectrumProcessingState = field(default_factory=SpectrumProcessingState)
    saved_gain: SavedGain | None = None
    phase_fit: PhaseFitResult | None = None
    gain_stopped: bool = False
    band_detection: dict[str, object] = field(default_factory=dict)
    # Only inactive stages. Their profiles omit the spectrum and processing history.
    stages: dict[int, tuple[list[SpectralBand], SpectrumProfileState]] = field(default_factory=dict)

    def at_step(self, result, processing, bands, *, restoring):
        """Move the active analysis into the recipe and retrieve the target analysis."""
        current = len(self.processing.operations)
        target = len(processing.operations)
        last = target + len(processing.redo)
        stages = {i: data for i, data in self.stages.items() if i <= last and i != target}
        if current <= last and current != target and (
            bands or self.band_detection or self.results or self.residual_results or self.browse_records
            or self.selected_results or self.cumulative_unassigned_bands or self.saved_gain or self.phase_fit
        ):
            stages[current] = (bands, replace(self, spectrum=None, processing=SpectrumProcessingState(), stages={}))
        restored, profile = (self.stages.get(target) if restoring else None) or ([], SpectrumProfileState())
        return replace(profile, spectrum=result, processing=processing, stages=stages), restored
