from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import math

from vibrational_finder.core.scientific_options import BandDetectionOptions
from vibrational_finder.interface_model.bands import nearest_band_sample, project_band_card
from vibrational_finder.models import SpectralBand
from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.plugin_api.frontend import ADD_PLOT_BAND, DELETE_PLOT_BAND, MOVE_PLOT_BAND
from vibrational_finder.plugin_api.plot_bands import BandCardView, BandPlotView
from vibrational_finder.project_document import ProjectDocument
from vibrational_finder.project_model import observed_by_id
from vibrational_finder.project_tree_commands import select_spectrum


def band_target(spectrum_id: str, index: int) -> ArtifactRef:
    return ArtifactRef("measured-band", f"{spectrum_id}:{index}")


class BandController:
    """Qt-free project mutations for automatic and manual spectral bands."""

    def __init__(self, document: ProjectDocument) -> None:
        self.document = document

    @property
    def project(self):
        return self.document.state

    def _spectrum(self, spectrum_id: str):
        spectrum = observed_by_id(self.project).get(spectrum_id)
        if spectrum is None:
            raise ValueError(f"Unknown observed spectrum: {spectrum_id!r}.")
        return spectrum

    @staticmethod
    def _validated(band: SpectralBand) -> SpectralBand:
        for name in ("position", "intensity", "width", "prominence", "confidence"):
            if not math.isfinite(float(getattr(band, name))):
                raise ValueError(f"Band {name} must be finite.")
        if band.width < 0:
            raise ValueError("Band width cannot be negative.")
        if not 0 <= band.confidence <= 1:
            raise ValueError("Band confidence must be between 0 and 1.")
        return band

    def bands(self, spectrum_id: str) -> list[SpectralBand]:
        self._spectrum(spectrum_id)
        return self.project.sample_bands.get(spectrum_id, [])

    def selected(self) -> ArtifactRef | None:
        index = self.selected_row()
        return band_target(self.project.active_spectrum_key, index) if index is not None else None

    def selected_card(self) -> BandCardView | None:
        index = self.selected_row()
        if index is None:
            return None
        spectrum = self.document.active_spectrum()
        if spectrum is None:
            return None
        return project_band_card(spectrum, self.project.sample_bands[spectrum.id][index], band_target(spectrum.id, index))

    def selected_row(self) -> int | None:
        selection = self.document.band_selection
        if selection is None:
            return None
        owner, band = selection
        if owner == self.project.active_spectrum_key:
            for index, current in enumerate(self.project.sample_bands.get(owner, ())):
                if current is band:
                    return index
        self.document.band_selection = None
        return None

    def _resolve_target(self, target):
        if not isinstance(target, ArtifactRef) or target.kind != "measured-band" or not isinstance(target.id, str):
            return None
        owner, separator, row = target.id.rpartition(":")
        bands = self.project.sample_bands.get(owner, ())
        if not separator or not row.isascii() or not row.isdecimal() or len(row) > len(str(len(bands))):
            return None
        index = int(row)
        if index >= len(bands) or target != band_target(owner, index):
            return None
        return owner, index, bands[index]

    def select(self, target: ArtifactRef, *, before_focus=None):
        """Resolve a displayed band and focus its spectrum without editing project data."""
        resolved = self._resolve_target(target)
        if resolved is None:
            return None
        owner, index, band = resolved
        selection = select_spectrum(self.document, owner, before_change=before_focus)
        if selection is None:
            return None
        self.document.band_selection = (owner, band)
        return selection, index, band

    def edit_plot(self, plot: BandPlotView, command, *, before_focus=None):
        """Commit a graph edit in spectrum coordinates and return the resulting focus."""
        action = command.action_id
        if plot.preview or command.selected_paths or len(command.targets) != 1:
            raise ValueError("Choose a target on the current spectrum plot.")
        target = command.targets[0]
        if action == ADD_PLOT_BAND and target == plot.add_target and plot.add_target is not None:
            owner = target.id
            index = None
        elif action in (MOVE_PLOT_BAND, DELETE_PLOT_BAND) and any(mark.target == target for mark in plot.markers):
            resolved = self._resolve_target(target)
            if resolved is None:
                raise ValueError("Choose a target on the current spectrum plot.")
            owner, index, band = resolved
        else:
            raise ValueError("Choose a target on the current spectrum plot.")

        parameters = command.parameters
        if action == DELETE_PLOT_BAND:
            if parameters:
                raise ValueError("Delete a plotted peak without a position.")
        else:
            position = parameters.get("position")
            if parameters.keys() != {"position"} or type(position) not in (int, float):
                raise ValueError("Choose a peak position within the spectrum.")
            try:
                position = float(position)
            except OverflowError:
                raise ValueError("Choose a peak position within the spectrum.") from None
            spectrum = self._spectrum(owner)
            sample = nearest_band_sample(spectrum, position)
            if sample is None:
                raise ValueError("Choose a peak position within the spectrum.")
            intensity = float(spectrum.y[sample])

        selection = select_spectrum(self.document, owner, before_change=before_focus)
        if selection is None:
            raise ValueError("Choose a target on the current spectrum plot.")
        if action == DELETE_PLOT_BAND:
            removed = self.remove(owner, index)
            current = self.document.band_selection
            if current is not None and current[0] == owner and current[1] is removed:
                self.document.band_selection = None
        else:
            if action == ADD_PLOT_BAND:
                band = self.add(owner, SpectralBand(position=position, intensity=intensity))
            else:
                if position != band.position or intensity != band.intensity:
                    band = self.update(owner, index, position=position, intensity=intensity)
            self.document.band_selection = (owner, band)
        return selection

    def edit_row(self, spectrum_id, command, value=None):
        from vibrational_finder.interface_model.bands import BAND_FIELDS, band_cell
        from vibrational_finder.interface_model.commands import Command

        if command == Command.ADD_BAND and value is None:
            x = self._spectrum(spectrum_id).x
            position = float(x[len(x) // 2]) if len(x) else 0.
            self.add(spectrum_id, SpectralBand(position=position, intensity=1.))
        elif command == Command.DELETE_BAND and type(value) is int:
            self.remove(spectrum_id, value)
        elif command == Command.EDIT_BAND and band_cell(value):
            row, field, text = value
            self.update(spectrum_id, row, **{field: float(text.replace(",", ".")) if BAND_FIELDS[field] else text})
        else:
            raise ValueError("Invalid band edit.")

    def detect(
        self,
        spectrum_id: str,
        options: BandDetectionOptions | None = None,
    ) -> list[SpectralBand]:
        from vibrational_finder.band_detection import detect_project_bands

        return detect_project_bands(self._spectrum(spectrum_id), options, self.document._generation)

    def replace_detected(self, spectrum_id: str, bands: list[SpectralBand], *, detection=None) -> list[SpectralBand]:
        from vibrational_finder.profile_state import SpectrumProfileState

        spectrum = self._spectrum(spectrum_id)
        replacement = [deepcopy(self._validated(band)) for band in bands]
        if detection or spectrum_id in self.project.profile_states:
            profile = self.project.profile_states.setdefault(spectrum_id, SpectrumProfileState(spectrum=spectrum))
            profile.band_detection = deepcopy(detection or {})
        self.project.sample_bands[spectrum_id] = replacement
        self.document.mark_changed()
        return replacement

    def add(self, spectrum_id: str, band: SpectralBand) -> SpectralBand:
        self._spectrum(spectrum_id)
        stored = deepcopy(self._validated(band))
        self.project.sample_bands.setdefault(spectrum_id, []).append(stored)
        self.document.mark_changed()
        return stored

    def update(self, spectrum_id: str, index: int, **changes: object) -> SpectralBand:
        bands = self.bands(spectrum_id)
        if not 0 <= index < len(bands):
            raise IndexError("Band row is out of range.")
        allowed = {
            "position",
            "intensity",
            "width",
            "prominence",
            "mode",
            "assignment",
            "symmetry",
            "polarization",
            "orientation",
            "source_comment",
            "confidence",
            "assigned_candidate_keys",
        }
        unknown = set(changes) - allowed
        if unknown:
            raise ValueError(f"Unknown band fields: {', '.join(sorted(unknown))}.")
        previous = bands[index]
        updated = self._validated(replace(previous, **changes))
        bands[index] = updated
        selection = self.document.band_selection
        if selection is not None and selection[0] == spectrum_id and selection[1] is previous:
            self.document.band_selection = (spectrum_id, updated)
        self.document.mark_changed()
        return updated

    def remove(self, spectrum_id: str, index: int) -> SpectralBand:
        bands = self.bands(spectrum_id)
        if not 0 <= index < len(bands):
            raise IndexError("Band row is out of range.")
        removed = bands.pop(index)
        self.document.mark_changed()
        return removed
