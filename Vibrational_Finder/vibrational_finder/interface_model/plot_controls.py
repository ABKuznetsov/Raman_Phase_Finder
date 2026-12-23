"""Built-in plot controls independent of widgets and signal wiring."""

from dataclasses import dataclass

from vibrational_finder.plugin_api.frontend import ALL_SELECTED, ONE_SPECTRUM

from .language import Labelled

from .commands import Command


ASPECT_RATIOS = {
    "1:1": 1.0, "2:1": 2.0, "4:2": 2.0, "Vertical 4:2": 0.5,
    "18:6": 3.0, "4:3": 4 / 3, "16:9": 16 / 9,
}
PLOT_ASPECT_DIALOG = {
    "Fit": None,
    **{mode: ASPECT_RATIOS[mode] for mode in ("1:1", "2:1", "4:2", "Vertical 4:2", "18:6", "16:9", "4:3")},
    "Custom": None,
}
PHASE_LEGEND_CHOICES = (
    ("common", "Common to all spectra"),
    ("individual", "Individual per spectrum"),
    ("hidden", "Hidden"),
)
SUBTRACTION_LAYER_OPTIONS = (
    ("Profile", "profile", False), ("Modes", "modes", False),
    ("Vibration", "assignments", False), ("Marker", "markers", True),
    ("Wavenumbers", "positions", False), ("Components", "gaussians", False),
    ("Visible", "visible", True),
)


@dataclass(frozen=True, slots=True)
class PhaseDisplaySpec:
    columns: tuple[tuple[str, str, bool], ...]
    traces: tuple[tuple[str, str, bool], ...]


PHASE_DISPLAY = PhaseDisplaySpec(
    columns=SUBTRACTION_LAYER_OPTIONS,
    traces=(("Experiment", "experiment", False), ("Residual (dashed)", "residual", True),
            ("Background", "background", True), ("Removed band markers", "removed_markers", True),
            ("Remaining band markers", "remaining_markers", True)),
)


def trace_setting(field):
    suffix = "" if field in ("removed_markers", "remaining_markers") else "_visible"
    return f"subtraction_{field}{suffix}"


PLOT_LAYER_TOGGLES = (
    ("Grid", "grid_visible", False, ""),
    ("Reference profile", "layer_phase_profiles_visible", True, ""),
    ("Reference peak lines", "layer_phase_ticks_visible", True, ""),
    ("Phase markers", "layer_reference_peak_markers_visible", False, ""),
    ("Reference ticks below spectrum", "layer_reference_shift_ticks_visible", True, ""),
    ("Mode labels", "layer_reference_mode_labels_visible", True,
     "Show the mode or symmetry above annotated Raman bands."),
    ("Vibration assignments", "layer_reference_assignment_labels_visible", False,
     "Show the bond or vibration type above annotated Raman bands."),
)


@dataclass(frozen=True, slots=True)
class ToggleSpec(Labelled):
    id: str
    command: Command
    label_key: str
    tooltip: str


@dataclass(frozen=True, slots=True)
class SliderSpec(Labelled):
    label_key: str
    minimum: int
    maximum: int
    default: int


@dataclass(frozen=True, slots=True)
class PlotControlSpec:
    display_modes: tuple[tuple[str, str], ...]
    display_tooltip: str
    aspect_modes: tuple[str, ...]
    aspect_tooltip: str
    toggles: tuple[ToggleSpec, ...]
    offset: SliderSpec
    groups: tuple[tuple[str, ...], ...]
    dialog_aspects: tuple[tuple[str, float | None], ...]
    phase_legend_modes: tuple[tuple[str, str], ...]
    layer_toggles: tuple[tuple[str, str, bool, str], ...]
    subtraction_layers: tuple[tuple[str, str, bool], ...]


PLOT_CONTROLS = PlotControlSpec(
    display_modes=((ONE_SPECTRUM, "One spectrum"), (ALL_SELECTED, "All selected")),
    display_tooltip="One: show only the active spectrum.\n"
                    "All selected: show checked spectra compatible with the displayed method and units.",
    aspect_modes=("Fit", "1:1", "2:1", "4:3", "16:9", "Custom", "4:2", "Vertical 4:2", "18:6"),
    aspect_tooltip="Plot aspect ratio",
    toggles=(
        ToggleSpec("normalize", Command.NORMALIZE_DISPLAY, "Normalize",
                   "Scale each displayed spectrum to 0–1 before stacking. Does not modify the data."),
        ToggleSpec("calibrate", Command.CALIBRATE_AXIS, "Calibrate", "Preview a correction to the spectral axis"),
        ToggleSpec("all_black", Command.ALL_OBSERVED_BLACK, "All black",
                   "Show all experimental spectra in black. Turn off to restore their colors. "
                   "Phase markers and reference curves keep their colors."),
    ),
    offset=SliderSpec("Offset", 0, 150, 10),
    groups=(("display",), ("aspect",), ("normalize",), ("offset_label", "offset", "offset_value"),
            ("calibrate",), ("all_black",)),
    dialog_aspects=tuple(PLOT_ASPECT_DIALOG.items()),
    phase_legend_modes=PHASE_LEGEND_CHOICES,
    layer_toggles=PLOT_LAYER_TOGGLES,
    subtraction_layers=SUBTRACTION_LAYER_OPTIONS,
)


DISPLAY_MODES = frozenset(mode for mode, _ in PLOT_CONTROLS.display_modes)
DISPLAY_COMMANDS = (Command.DISPLAY_MODE, Command.DISPLAY_OFFSET, Command.NORMALIZE_DISPLAY)


def valid_display_value(command: str, value: object) -> bool:
    if command == Command.DISPLAY_MODE:
        return type(value) is str and value in DISPLAY_MODES
    if command == Command.DISPLAY_OFFSET:
        offset = PLOT_CONTROLS.offset
        return type(value) is int and offset.minimum <= value <= offset.maximum
    return command == Command.NORMALIZE_DISPLAY and type(value) is bool
