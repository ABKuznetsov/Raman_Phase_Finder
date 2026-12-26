from __future__ import annotations

from dataclasses import dataclass, field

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
