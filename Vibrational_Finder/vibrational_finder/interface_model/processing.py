"""Sections and buttons for the built-in processing and project panels."""

from dataclasses import dataclass

from .language import Labelled, tr

from .commands import Command


@dataclass(frozen=True, slots=True)
class ProcessingSectionSpec:
    key: str
    title_key: str
    hint: str
    initially_expanded: bool = False

    @property
    def title(self):
        return tr(self.title_key)


@dataclass(frozen=True, slots=True)
class PanelButtonSpec(Labelled):
    command: Command
    label_key: str
    tooltip: str = ""
    accessible_name: str = ""


PROCESSING_SECTIONS = (
    ProcessingSectionSpec("smooth", "Smoothing", "Configure smoothing for the active spectrum."),
    ProcessingSectionSpec("background", "Background", "Estimate and remove the spectral background."),
    ProcessingSectionSpec("phase_deconvolution", "Phase deconvolution",
                          "Subtract modeled bands of accepted phases above the background."),
    ProcessingSectionSpec("crop", "Crop spectrum", "Limit the active spectral range."),
    ProcessingSectionSpec("despike", "Despike", "Remove narrow acquisition spikes."),
    ProcessingSectionSpec("normalize", "Normalization", "Configure spectrum normalization."),
    ProcessingSectionSpec("calibration", "Axis calibration", "Apply a reversible spectral-axis correction."),
    ProcessingSectionSpec("bands", "Bands", "Detect or edit spectral bands."),
)
PROCESSING_HISTORY_BUTTONS = (
    PanelButtonSpec(Command.UNDO_PROCESSING, "Undo processing"),
    PanelButtonSpec(Command.RESET_PROCESSING, "Reset spectrum"),
)
PROCESSING_UNAVAILABLE_HINT = "Import or select a Raman spectrum to enable processing."
PROJECT_ADD_SERIES_BUTTON = PanelButtonSpec(
    Command.ADD_SERIES, "+  Add series", "Add a named series to the project tree", "Add series",
)
PROJECT_ORDER_LABEL = "Order"
PROJECT_ORDER_BUTTONS = (
    PanelButtonSpec(Command.MOVE_UP, "Up", "Move the selected series or spectrum up"),
    PanelButtonSpec(Command.MOVE_DOWN, "Down", "Move the selected series or spectrum down"),
)
