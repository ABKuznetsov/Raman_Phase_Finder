"""Backend-neutral commands for the project's spectrum display settings."""

from dataclasses import dataclass

from vibrational_finder.interface_model.commands import Command
from vibrational_finder.interface_model.plot_controls import PLOT_CONTROLS
from vibrational_finder.project_document import ProjectDocument
from vibrational_finder.project_state import ProjectUiState


_DISPLAY_MODES = frozenset(mode for mode, _ in PLOT_CONTROLS.display_modes)
_OFFSET = PLOT_CONTROLS.offset


@dataclass(frozen=True, slots=True)
class PlotDisplaySettings:
    mode: str
    normalized: bool
    offset_percent: int

    @property
    def stacked(self) -> bool:
        return self.mode == "All selected"


def plot_display_settings(ui: ProjectUiState) -> PlotDisplaySettings:
    """Project stored settings using the existing display defaults and bounds."""
    return PlotDisplaySettings(
        mode=ui.display_mode if ui.display_mode in _DISPLAY_MODES else "One",
        normalized=ui.normalization_mode != "none",
        offset_percent=max(_OFFSET.minimum, min(ui.multi_offset, _OFFSET.maximum)),
    )


def apply_plot_display_command(
    document: ProjectDocument, command: Command, value: str | bool | int,
) -> bool:
    """Apply one valid display edit, leaving measured and processed data alone."""
    if command == Command.DISPLAY_MODE and isinstance(value, str) and value in _DISPLAY_MODES:
        return document.set_display_mode(value)
    if command == Command.DISPLAY_OFFSET and type(value) is int and _OFFSET.minimum <= value <= _OFFSET.maximum:
        return document.set_display_offset(value)
    if command == Command.NORMALIZE_DISPLAY and isinstance(value, bool):
        if value != plot_display_settings(document.state.ui).normalized:
            document.set_display_normalization(value)
            return True
    return False
