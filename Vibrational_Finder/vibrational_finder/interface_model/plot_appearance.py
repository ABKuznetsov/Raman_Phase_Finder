"""Descriptions of the editable plot appearance for desktop and headless clients."""

from dataclasses import dataclass
import re

from .plot_controls import PLOT_CONTROLS
from vibrational_finder.plot_view_commands import plot_appearance_value


@dataclass(frozen=True, slots=True)
class PlotField:
    key: str
    label: str
    bounds: tuple[float, ...] = ()
    choices: tuple[tuple[str, str], ...] = ()
    color: bool = False

    @property
    def default(self):
        return plot_appearance_value({}, self.key)

    def parse(self, value):
        if self.choices:
            if value not in {key for key, _ in self.choices}:
                raise ValueError(self.label)
        elif isinstance(self.default, bool):
            if type(value) is not bool:
                raise ValueError(self.label)
        elif self.bounds:
            value = int(value) if isinstance(self.default, int) else float(str(value).replace(",", "."))
            if not self.bounds[0] <= value <= self.bounds[1]:
                raise ValueError(self.label)
        else:
            value = value.strip()
            if self.color and (value or self.default) and not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
                raise ValueError(self.label)
        return value


def _axis_fields(axis):
    fields = [
        PlotField(f"{axis}_axis_visible", "Visible"),
        PlotField(f"{axis}_axis_values_visible", "Values"),
        PlotField(f"{axis}_axis_label_visible", "Label"),
        PlotField(f"{axis}_axis_label", "Text"),
    ]
    if axis in ("bottom", "top"):
        fields.append(PlotField(f"{axis}_axis_scale", "Units",
                                choices=(("wavenumber", "cm⁻¹"), ("nm", "nm"))))
    else:
        fields.append(PlotField(f"{axis}_axis_unit", "Unit"))
    return tuple(fields)


PlotAppearanceSpec = tuple[tuple[str, tuple[tuple[str, tuple[PlotField, ...]], ...]], ...]


PLOT_APPEARANCE: PlotAppearanceSpec = (
    ("Graph", (
        ("Title", (
            PlotField("title_visible", "Show"),
            PlotField("title_text", "Text"),
            PlotField("title_font_size", "Font", (8, 24, 1)),
            PlotField("title_color", "Color", color=True),
        )),
        *((side, _axis_fields(side.lower())) for side in ("Bottom", "Top", "Left", "Right")),
        ("Axes", (
            PlotField("label_font_size", "Axis label font", (8, 24, 1)),
            PlotField("tick_font_size", "Tick font", (7, 20, 1)),
            PlotField("axis_color", "Axis color", color=True),
            PlotField("axis_width", "Axis width", (0.5, 4., .1)),
            PlotField("tick_length", "Tick length", (0, 24, 1)),
            PlotField("x_major_tick_spacing", "X major tick step", (0., 1000., .1)),
            PlotField("x_minor_tick_spacing", "X minor tick step", (0., 1000., .1)),
            PlotField("y_major_tick_spacing", "Y major tick step", (0., 1_000_000., 1.)),
            PlotField("y_minor_tick_spacing", "Y minor tick step", (0., 1_000_000., 1.)),
        )),
        ("Plot Area", (
            PlotField("aspect_mode", "Format", choices=tuple((key, key) for key, _ in PLOT_CONTROLS.dialog_aspects)),
            PlotField("custom_aspect_width", "Ratio width", (.1, 100., .1)),
            PlotField("custom_aspect_height", "Ratio height", (.1, 100., .1)),
            PlotField("plot_border_visible", "Frame"),
            PlotField("plot_border_color", "Frame color", color=True),
            PlotField("plot_border_width", "Frame width", (0, 8, 1)),
            PlotField("grid_visible", "Grid"),
            PlotField("grid_color", "Grid color", color=True),
            PlotField("grid_width", "Grid width", (.2, 4., .1)),
            PlotField("grid_alpha", "Grid alpha", (0., 1., .02)),
            PlotField("legend_visible", "Spectrum names"),
            PlotField("phase_names_visible", "Phase names"),
            PlotField("mode_legend_visible", "Mode and assignment key"),
            PlotField("legend_examples", "Label examples in legend"),
            PlotField("label_symmetry", "Show symmetry with modes"),
            PlotField("label_density", "Band label density", choices=(
                ("auto", "Automatic"), ("all", "All labels"), ("pinned", "Pinned labels only"))),
            PlotField("legend_font_size", "Legend font", (7, 20, 1)),
            PlotField("legend_color", "Legend color", color=True),
            PlotField("multi_phase_legend_mode", "Phase legend layout", choices=PLOT_CONTROLS.phase_legend_modes),
            PlotField("cursor_vertical_line_visible", "Vertical cursor line"),
        )),
    )),
    ("Profile", (
        ("Layers", tuple(PlotField(key, label) for key, label in (
            ("layer_observed_visible", "Observed spectrum"),
            ("layer_preview_peak_positions_visible", "Reference preview"),
            ("layer_total_profile_visible", "Processed spectrum"),
            ("layer_phase_profiles_visible", "Reference profile"),
            ("layer_background_visible", "Background"),
            ("layer_phase_ticks_visible", "Reference peak lines"),
            ("layer_reference_shift_ticks_visible", "Reference bottom ticks"),
            ("layer_reference_mode_labels_visible", "Mode labels"),
            ("layer_reference_assignment_labels_visible", "Vibration assignments"),
            ("layer_reference_peak_markers_visible", "Assignment markers"),
            ("layer_peak_labels_visible", "Band labels"),
            ("layer_unknown_peaks_visible", "Unassigned bands"),
        ))),
        ("Lines", (
            PlotField("observed_color", "Observed color", color=True),
            PlotField("calculated_color", "Processed color", color=True),
            PlotField("background_color", "Background color", color=True),
            PlotField("reference_color", "Reference color", color=True),
            PlotField("observed_width", "Observed width", (.5, 5., .1)),
            PlotField("calculated_width", "Reference and processed width", (.5, 5., .1)),
        )),
        ("Markers", (
            PlotField("marker_size", "Size", (3, 18, 1)),
            PlotField("marker_shape", "Shape", choices=tuple((key, key) for key in (
                "Circle", "Triangle", "Diamond", "Square",
            ))),
        )),
    )),
)
_FIELDS = {field.key: field for _, sections in PLOT_APPEARANCE for _, fields in sections for field in fields}
FACTORY_PLOT_APPEARANCE = {key: field.default for key, field in _FIELDS.items()}


def appearance_form_values(stored):
    return {key: plot_appearance_value(stored, key) for key in _FIELDS}
