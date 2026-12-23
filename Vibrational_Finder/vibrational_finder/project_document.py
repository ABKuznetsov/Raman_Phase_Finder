from __future__ import annotations

from collections.abc import Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from vibrational_finder.interface_model.workbench import CoreWorkbench

from vibrational_finder.core.incremental_processing import ProcessingSession
from vibrational_finder.core.map_results import MapResults
from vibrational_finder.core.models import SignalTrace
from vibrational_finder.interface_model.commands import Command
from vibrational_finder.interface_model.workspace_actions import VISIBILITY
from vibrational_finder.models import ObservedSpectrum, SpectralBand
from vibrational_finder.project_model import append_observed_spectrum
from vibrational_finder.project_state import VibrationalProjectState


def snapshot_project(state: VibrationalProjectState) -> VibrationalProjectState:
    """Freeze the live document for writing without deep-copying every float."""
    from vibrational_finder.services.reference_card_io import reference_profiles

    memo: dict[int, object] = {}

    def copy_axes(*axes: object) -> None:
        for axis in axes:
            if isinstance(axis, list) and id(axis) not in memo:
                memo[id(axis)] = axis.copy()

    def copy_coordinates(trace: SignalTrace | None) -> None:
        if trace is not None:
            copy_axes(trace.x, trace.y)

    def copy_card(result) -> None:
        copy_coordinates(result.candidate.reference)
        copy_coordinates(result.aligned_reference)
        if result.candidate.card_payload is not None:
            for profile in reference_profiles(result.candidate.card_payload):
                copy_axes(profile.get("x"), profile.get("y"))

    for trace in (*state.raman_spectra, *state.original_observed.values(), *state.reference_spectra):
        copy_coordinates(trace)
    for result in state.working_references:
        copy_card(result)
    for profile in state.profile_states.values():
        copy_coordinates(profile.spectrum)
        for result in (*profile.results, *profile.residual_results, *profile.selected_results):
            copy_card(result)
    return deepcopy(state, memo)


@dataclass(frozen=True, slots=True)
class ProjectSaveRequest:
    """Detached project snapshot prepared on the owner thread."""

    snapshot: VibrationalProjectState = field(repr=False)
    path: Path
    overwrite: bool
    revision: int
    content_revision: int
    generation: object = field(repr=False)

    def write(self) -> Path:
        from vibrational_finder.io.project_io import save_project

        return save_project(self.snapshot, self.path, overwrite=self.overwrite)


@dataclass(frozen=True, slots=True)
class _ImportStep:
    spectrum_id: str
    prior_active_id: str | None
    prior_content_revision: int


@dataclass(slots=True)
class ProjectDocument:
    """Runtime lifecycle state around the portable spectroscopy project model."""

    state: VibrationalProjectState
    path: Path | None = None
    revision: int = 0
    saved_revision: int = 0
    _generation: object = field(default_factory=ProcessingSession, init=False, repr=False, compare=False)
    map_results: MapResults = field(default_factory=MapResults, init=False, repr=False, compare=False)
    _content_revision: int = field(init=False, repr=False, compare=False)
    _saved_content_revision: int = field(init=False, repr=False, compare=False)
    _import_history: list[_ImportStep] = field(default_factory=list, init=False, repr=False, compare=False)
    _analysis_mode: str = field(init=False, repr=False, compare=False)
    _workbench: CoreWorkbench | None = field(default=None, init=False, repr=False, compare=False)
    band_selection: tuple[str, SpectralBand] | None = field(default=None, init=False, repr=False, compare=False)

    @property
    def workbench(self) -> CoreWorkbench:
        if self._workbench is None:
            from vibrational_finder.interface_model.workbench import CoreWorkbench

            self._workbench = CoreWorkbench(self.state)
        return self._workbench

    def close_workbench(self) -> None:
        if self._workbench is not None:
            self._workbench.close()
            self._workbench = None

    def sync_spectrum_index(self) -> None:
        if self._workbench is not None:
            self._workbench.sync_spectra(self.state)

    def normalize_workspace(self) -> None:
        """Only opening a project or losing the active trace calls for a default focus."""
        reference_only = self.state.active_spectrum_key is None
        self.state.normalize()
        if reference_only:
            self.state.active_spectrum_key = None
        self.sync_spectrum_index()

    def workspace_edit(self, command: str, value):
        """A standalone document has no desktop or external SDK dependency."""
        return self._workbench.edit(command, value) if self._workbench is not None else value

    def __post_init__(self) -> None:
        self.state.normalize()
        self._restore_analysis_mode()
        if self.path is not None:
            self.path = Path(self.path).absolute()
        self._content_revision = self.revision
        self._saved_content_revision = self.saved_revision

    @property
    def dirty(self) -> bool:
        return self.revision != self.saved_revision

    def replace_state(self, state: VibrationalProjectState, *, path: Path | None) -> None:
        state.normalize()
        replacement = type(self._workbench)(state) if self._workbench is not None else None
        self.close_workbench()
        self._workbench = replacement
        self.state = state
        self._restore_analysis_mode()
        self.path = Path(path).absolute() if path is not None else None
        self.revision = 0
        self.saved_revision = 0
        self._content_revision = 0
        self._saved_content_revision = 0
        self._generation = ProcessingSession()
        self.band_selection = None
        self.map_results = MapResults()
        self._import_history.clear()

    def active_spectrum(self, view: str = "project") -> ObservedSpectrum | None:
        key = self.state.active_spectrum_key
        if self._workbench is not None or view != "project":
            key = self.workbench.selected_id(view)
        return self._spectrum_by_id(key)

    def focus_spectrum(self, spectrum_id: str | None) -> ObservedSpectrum | None:
        """Set the focus without changing visibility, dirty state or import history."""
        spectrum = self._spectrum_by_id(spectrum_id)
        key = spectrum.id if spectrum is not None else None
        if key != self.state.active_spectrum_key:
            self.band_selection = None
        self.state.active_spectrum_key = self._workbench.focus(key) if self._workbench is not None else key
        return spectrum

    def _spectrum_by_id(self, spectrum_id: str | None) -> ObservedSpectrum | None:
        if spectrum_id is None:
            return None
        return next((trace for trace in self.state.raman_spectra if trace.id == spectrum_id), None)

    def _visible_ids(self, spectrum_ids: Iterable[str]) -> set[str]:
        return {trace.id for trace in self.state.raman_spectra}.intersection(spectrum_ids)

    def set_visible_spectra(self, spectrum_ids: Iterable[str]) -> bool:
        visible = self._visible_ids(spectrum_ids)
        if visible == self.state.visible_observed_keys:
            return False
        self.state.visible_observed_keys = set(self.workspace_edit(VISIBILITY, sorted(visible)))
        self.mark_changed()
        return True

    def set_display_mode(self, mode: str) -> bool:
        if self.state.ui.display_mode == mode:
            return False
        self.state.ui.display_mode = self.workspace_edit(Command.DISPLAY_MODE, mode)
        self.mark_changed()
        return True

    def set_display_offset(self, percent: int) -> bool:
        if self.state.ui.multi_offset == percent:
            return False
        self.state.ui.multi_offset = self.workspace_edit(Command.DISPLAY_OFFSET, percent)
        self.mark_changed()
        return True

    def set_display_normalization(self, enabled: bool) -> bool:
        if (self.state.ui.normalization_mode != "none") == enabled:
            return False
        enabled = self.workspace_edit(Command.NORMALIZE_DISPLAY, enabled)
        self.state.ui.normalization_mode = "max" if enabled else "none"
        self.mark_changed()
        return True

    @property
    def analysis_mode(self) -> str:
        return self._analysis_mode

    def set_analysis_mode(self, mode: str) -> None:
        if mode not in {"auto", "search", "bands"}:
            raise ValueError(f"Unknown search mode: {mode}")
        self._analysis_mode = mode
        self.state.ui.search_mode = "auto" if mode == "auto" else "search"

    def _restore_analysis_mode(self) -> None:
        mode = self.state.ui.search_mode
        if mode not in {"auto", "search"}:
            active = self.state.profile_states.get(self.state.active_spectrum_key)
            mode = "auto" if active is not None and (active.residual_results or active.saved_gain is not None) else "search"
        self._analysis_mode = mode

    def capture_workspace(
        self, *, visible_spectrum_ids: Iterable[str], display_mode: str, offset_percent: int,
        normalized: bool, aspect_mode: str, tree_expansion: Mapping[str, bool],
    ) -> VibrationalProjectState:
        """Capture adapter values for saving without registering a new edit."""
        state = self.state
        state.visible_observed_keys = self._visible_ids(visible_spectrum_ids)
        ui = state.ui
        ui.display_mode = display_mode
        ui.multi_offset = offset_percent
        ui.normalization_mode = "max" if normalized else "none"
        ui.plot_view_settings = {**deepcopy(ui.plot_view_settings), "aspect_mode": aspect_mode}
        ui.tree_expansion_state = dict(tree_expansion)
        ui.search_mode = "auto" if self.analysis_mode == "auto" else "search"
        self.normalize_workspace()
        return state

    def mark_changed(self) -> None:
        """A non-import edit sets a new content revision and ends import undo."""
        self.revision += 1
        self._content_revision = self.revision
        self._import_history.clear()

    def mark_saved(self, path: Path, *, revision: int | None = None) -> None:
        self.path = Path(path).absolute()
        self.saved_revision = self.revision if revision is None else revision
        self._saved_content_revision = self._content_revision if self.saved_revision == self.revision else self.saved_revision

    @property
    def can_undo_import(self) -> bool:
        return bool(self._import_history)

    def import_observed(self, spectrum: ObservedSpectrum, *, metadata: Mapping[str, str] | None = None) -> None:
        existing_active = self.state.active_spectrum_key
        previous_content = self._content_revision
        append_observed_spectrum(self.state, spectrum)
        if metadata:
            self.state.sample_metadata[spectrum.id] = dict(metadata)
        self.state.active_spectrum_key = spectrum.id
        self.sync_spectrum_index()
        self.revision += 1
        self._content_revision = self.revision
        self._import_history.append(_ImportStep(spectrum.id, existing_active, previous_content))

    def undo_import(self) -> bool:
        if not self._import_history:
            return False
        step = self._import_history.pop()
        state = self.state
        spectrum_id = step.spectrum_id
        state.raman_spectra = [item for item in state.raman_spectra if item.id != spectrum_id]
        state.spectrum_order_ids.remove(spectrum_id)
        state.visible_observed_keys.discard(spectrum_id)
        state.original_observed.pop(spectrum_id, None)
        state.sample_metadata.pop(spectrum_id, None)
        if state.active_spectrum_key == spectrum_id:
            state.active_spectrum_key = step.prior_active_id
        self.sync_spectrum_index()
        self.revision += 1
        self._content_revision = step.prior_content_revision
        if self._content_revision == self._saved_content_revision:
            self.saved_revision = self.revision
        return True

    def prepare_save(self, path: str | Path | None = None, *, overwrite: bool = True) -> ProjectSaveRequest:
        target = Path(path).absolute() if path is not None else self.path
        if target is None:
            raise ValueError("A project path is required for the first save.")
        return ProjectSaveRequest(
            snapshot_project(self.state), target, overwrite, self.revision, self._content_revision, self._generation,
        )

    def complete_save(self, request: ProjectSaveRequest, saved: Path) -> bool:
        if request.generation is not self._generation:
            return False
        if self.path != saved:
            from vibrational_finder.io.project_sqlite import rebind_axes

            rebind_axes(self.state, saved)
        self.state._file_token = request.snapshot._file_token
        if request.snapshot.maps:
            # A user can select a different region while a save is in flight.
            from dataclasses import replace

            stored = {layer.data.revision: layer for layer in request.snapshot.maps}
            current = []
            for layer in self.state.maps:
                saved_layer = stored.get(layer.data.revision)
                if saved_layer is not None:
                    layer = replace(layer, data=saved_layer.data,
                                    image=saved_layer.image if layer.band == saved_layer.band else layer.image)
                current.append(layer)
            self.state.maps = tuple(current)
        self.state._legacy_archive = False
        self.path = saved
        self._saved_content_revision = request.content_revision
        self.saved_revision = self.revision if request.content_revision == self._content_revision else request.revision
        return True
