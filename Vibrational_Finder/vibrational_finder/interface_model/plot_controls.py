"""Built-in plot controls independent of widgets and signal wiring."""

from dataclasses import dataclass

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
    ("Visible", "visible", True), ("Phase profile", "profile", False), ("Gaussians", "gaussians", False),
    ("Markers", "markers", True), ("Wavenumbers", "positions", False),
    ("Mode labels", "modes", False), ("Vibration assignments", "assignments", False),
)
@dataclass(frozen=True, slots=True)
class PhaseDisplaySpec:
    columns: tuple[tuple[str, str, bool], ...]
    traces: tuple[tuple[str, str, bool], ...]

    def controls(self):
        for label, key, default in self.traces + self.columns:
            layer = {"profile": "profiles", "markers": "lines"}.get(key, key)
            yield "raman.phase." + layer, label, default


PHASE_DISPLAY = PhaseDisplaySpec(
    columns=(("Profile", "profile", False), ("Modes", "modes", False),
             ("Vibration", "assignments", False), ("Marker", "markers", True)),
    traces=(("Experiment", "experiment", False), ("Residual (dashed)", "residual", True),
            ("Background", "background", True)),
)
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
    display_modes=(("One", "One spectrum"), ("All selected", "All selected")),
    display_tooltip="One: show only the active spectrum.\n"
                    "All selected: show checked spectra compatible with the displayed method and units.",
    aspect_modes=("Fit", "1:1", "2:1", "4:3", "16:9", "Custom", "4:2", "Vertical 4:2", "18:6"),
    aspect_tooltip="Plot aspect ratio",
    toggles=(
        ToggleSpec("normalize", Command.NORMALIZE_DISPLAY, "Normalize",
                   "Scale each displayed spectrum to 0–1 before stacking. Does not modify the data."),
        ToggleSpec("calibrate", Command.CALIBRATE_AXIS, "Calibrate", "Apply axis calibration"),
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
