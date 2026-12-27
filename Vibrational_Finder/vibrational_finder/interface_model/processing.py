"""Sections and buttons for the built-in processing and project panels."""

from dataclasses import dataclass, replace
from math import isfinite

from vibrational_finder.core.scientific_options import (
    ARPLS_LOG10_LAMBDA, BandDetectionOptions, NATIVE_SMOOTHING_DEFAULTS, auto_smoothing_window,
)
from vibrational_finder.plugin_api.frontend import DECONVOLVE, ProcessingField, ProcessingPanel
from vibrational_finder.plugin_api.background import BASELINE_SLOT
from vibrational_finder.plugin_api.processing import BAND_DETECTION_SLOT, SMOOTHING_SLOT

from .commands import Command
from .language import Labelled, tr


@dataclass(frozen=True, slots=True)
class ProcessingSectionSpec(ProcessingPanel):
    @property
    def title(self):
        return tr(self.title_key)


@dataclass(frozen=True, slots=True)
class PanelButtonSpec(Labelled):
    command: Command
    label_key: str
    tooltip: str = ""
    accessible_name: str = ""


def _choices(key, label, default, pairs, **options):
    return ProcessingField(key, label, default, choices=tuple(pairs), **options)


def _integers(key, label, default, low, high, **options):
    return _choices(key, label, default, ((i, str(i)) for i in range(low, high + 1)), **options)


_SMOOTH = NATIVE_SMOOTHING_DEFAULTS
_BANDS = BandDetectionOptions()
_POWER = ARPLS_LOG10_LAMBDA
_PASSES = _integers("passes", "Passes", 1, 1, 3)
CALIBRATION_SECTION = "calibration"
PROCESSING_SECTIONS = (
    ProcessingSectionSpec("smooth", "Smoothing", "Configure smoothing for the active spectrum.", method_slot=SMOOTHING_SLOT, fields=(
        _choices("method", "Function", "savgol", (
            ("savgol", "Savitzky-Golay"), ("moving", "Moving average"), ("gaussian", "Gaussian"))),
        ProcessingField("window", "Window (points)", _SMOOTH["window"], 3, 101, 2, odd=True),
        _integers("polyorder", "Polynomial order", _SMOOTH["polyorder"], 2, 5, methods=("savgol",)),
        ProcessingField("gaussian_sigma", "Gaussian sigma", _SMOOTH["gaussian_sigma"], .1, 5., .1, 1,
                        methods=("gaussian",)),
        _PASSES,
    )),
    ProcessingSectionSpec("background", "Background", "Estimate and remove the spectral background.", method_slot=BASELINE_SLOT, fields=(
        _choices("method", "Function", "auto", (
            ("auto", "Auto (arPLS)"), ("arpls", "arPLS"), ("asls", "AsLS"), ("snip", "SNIP"),
            ("rolling_ball", "Rolling ball"), ("polynomial", "Polynomial"), ("constant", "Constant floor"))),
        ProcessingField(_POWER.id, _POWER.label, _POWER.default, _POWER.minimum, _POWER.maximum,
                        methods=("arpls", "asls")),
        ProcessingField("asymmetry", "AsLS asymmetry", .01, .001, .5, .005, 3, methods=("asls",)),
        ProcessingField("half_window", "Half window (points)", 40, 2, 300, methods=("snip", "rolling_ball")),
        ProcessingField("degree", "Polynomial degree", 10, 2, 30, methods=("polynomial",)),
        ProcessingField("percentile", "Floor percentile", 15, 0, 40, methods=("constant",)),
    )),
    ProcessingSectionSpec("phase_deconvolution", "Phase deconvolution",
                          "Subtract modeled bands of accepted phases above the background.",
                          action=DECONVOLVE, action_label="Phase deconvolution", phase_layers=True),
    ProcessingSectionSpec("crop", "Crop spectrum", "Limit the active spectral range.", axis_unit=True, fields=(
        ProcessingField("minimum", "Range start", 0., decimals=6),
        ProcessingField("maximum", "Range end", 0., decimals=6),
    )),
    ProcessingSectionSpec("despike", "Despike", "Remove narrow acquisition spikes.", fields=(
        ProcessingField("threshold", "Noise threshold", 8., 2., 30., .5, 1),
        _integers("max_width", "Maximum spike width", 2, 1, 6),
        ProcessingField("median_window", "Median window (points)", 5, 3, 21, 2, odd=True),
        _PASSES,
    )),
    ProcessingSectionSpec("normalize", "Normalization", "Configure spectrum normalization.", fields=(
        _choices("mode", "Mode", "max", (("none", "None"), ("max", "Maximum"), ("vector", "Vector norm"),
                                         ("area", "Integrated area"), ("snv", "Standard normal variate (SNV)"))),
    )),
    ProcessingSectionSpec(CALIBRATION_SECTION, "Axis calibration", "Preview an additive shift in the spectrum’s axis unit.",
                          operation="axis_offset", axis_unit=True, requires_preview=True, fields=(
        ProcessingField("offset", "Offset", 0., -10000., 10000., .1, 6),
    )),
    ProcessingSectionSpec("bands", "Bands", "Detect or edit spectral bands.", fields=(
        ProcessingField("min_prominence", "Minimum prominence", _BANDS.min_prominence, 0., 1., .01, 4),
        ProcessingField("min_distance_cm1", "Minimum distance, cm⁻¹", _BANDS.min_distance_cm1, 0., 10000., 1., 2),
        ProcessingField("min_width_cm1", "Minimum width, cm⁻¹", _BANDS.min_width_cm1, 0., 10000., 1., 2),
        ProcessingField("max_bands", "Maximum bands", _BANDS.max_bands, 1, 1000),
        _choices("direction", "Direction", _BANDS.direction,
                 (("auto", "Auto"), ("positive", "Positive bands"), ("negative", "Negative bands"))),
        _choices("backend", "Backend", _BANDS.backend,
                 (("auto", "Auto"), ("scipy", "SciPy"), ("ramanchada2", "Ramanchada2"))),
        ProcessingField("fit_peaks", "Fit Raman peak profiles", _BANDS.fit_peaks),
    ), action_label="Detect bands", apply_label="Apply detected", band_table=True, requires_preview=True,
                          method_slot=BAND_DETECTION_SLOT),
)


def processing_section(key, sections=PROCESSING_SECTIONS):
    return next(item for item in sections if item.key == key)


def bind_spectrum(section, x, y):
    """Resolve data-dependent defaults without holding a reference to the measurement."""
    kind = section.operation or section.key
    if kind == "crop" and len(x):
        low, high = float(min(x)), float(max(x))
        margin = max(abs(low), abs(high), 1.)
        bounds = {"minimum": low, "maximum": high}
        return replace(section, fields=tuple(
            replace(f, default=bounds[f.id], minimum=low - margin, maximum=high + margin)
            if f.id in bounds else f for f in section.fields))
    if kind == "smooth":
        return replace(section, fields=tuple(
            replace(f, default=auto_smoothing_window(x, y)) if f.id == "window" else f for f in section.fields))
    return section


def odd_window(value):
    return max(3, int(value)) | 1


def control_parameters(section, values):
    """Snap intermediate widget positions. Commands still require exact odd widths."""
    values = dict(values)
    for field in section.fields:
        value = values.get(field.id)
        if field.odd and type(value) is int and field.minimum <= value <= field.maximum:
            values[field.id] = odd_window(value)
    return panel_parameters(section, values)


def panel_parameters(section, values):
    """Validate raw host input. Hidden controls cannot change the effective method."""
    if values.keys() - {f.id for f in section.fields}:
        raise ValueError("Unknown processing parameter.")
    result = {}
    for f in section.fields:
        value = values.get(f.id, f.default)
        if f.choices:
            valid = any(type(value) is type(v) and value == v for v, _ in f.choices)
        elif isinstance(f.default, bool):
            valid = type(value) is bool
        else:
            valid = (type(value) in (int, float) and f.minimum <= value <= f.maximum and isfinite(value)
                     and (f.decimals or type(value) is int) and (not f.odd or value % 2 == 1))
            if valid and f.decimals:
                value = float(value)
        if not valid:
            raise ValueError(f"{tr(f.label)} — {tr('Invalid value')}")
        result[f.id] = value
    if section.key == CALIBRATION_SECTION:
        result["offset"] = round(result["offset"], section.fields[0].decimals)
    return {f.id: result[f.id] if f.enabled(result.get("method")) else f.default for f in section.fields}


def preview_parameters(section, values):
    params = panel_parameters(section, values)
    if section.key == CALIBRATION_SECTION and params["offset"] == 0.:
        raise ValueError(tr("Enter a nonzero axis offset."))
    return params


def panel_operation(section, values):
    from vibrational_finder.processing_state import ProcessingOperation

    kind = section.operation or section.key
    params = panel_parameters(section, values)
    if kind == "background":
        power = params.pop("log10_lambda")
        params["lam"] = None if params["method"] == "auto" else 10. ** power
    elif kind == "crop":
        params["minimum"], params["maximum"] = sorted((params["minimum"], params["maximum"]))
    return ProcessingOperation(kind, params)


PROCESSING_HISTORY_BUTTONS = (
    PanelButtonSpec(Command.UNDO_PROCESSING, "Undo processing"),
    PanelButtonSpec(Command.REDO_PROCESSING, "Redo processing"),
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
