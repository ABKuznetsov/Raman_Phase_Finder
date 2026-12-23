"""Backend-neutral commands for the project's spectrum display settings."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from vibrational_finder.interface_model.commands import Command
from vibrational_finder.interface_model.plot_controls import DISPLAY_MODES, PLOT_CONTROLS, valid_display_value
from vibrational_finder.plugin_api.frontend import ALL_SELECTED, ONE_SPECTRUM
from vibrational_finder.project_state import ProjectUiState

if TYPE_CHECKING:
    from vibrational_finder.project_document import ProjectDocument

_OFFSET = PLOT_CONTROLS.offset


@dataclass(frozen=True, slots=True)
class PlotDisplaySettings:
    mode: str
    normalized: bool
    offset_percent: int

    @property
    def stacked(self) -> bool:
        return self.mode == ALL_SELECTED


def plot_display_settings(ui: ProjectUiState) -> PlotDisplaySettings:
    """Project stored settings using the existing display defaults and bounds."""
    return PlotDisplaySettings(
        mode=ui.display_mode if ui.display_mode in DISPLAY_MODES else ONE_SPECTRUM,
        normalized=ui.normalization_mode != "none",
        offset_percent=max(_OFFSET.minimum, min(ui.multi_offset, _OFFSET.maximum)),
    )


def apply_plot_display_command(
    document: ProjectDocument, command: Command, value: str | bool | int,
) -> bool:
    """Apply one valid display edit, leaving measured and processed data alone."""
    if not valid_display_value(command, value):
        return False
    if command == Command.DISPLAY_MODE:
        return document.set_display_mode(value)
    if command == Command.DISPLAY_OFFSET:
        return document.set_display_offset(value)
    return document.set_display_normalization(value)
