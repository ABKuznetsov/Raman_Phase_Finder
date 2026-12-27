"""Display preferences and style decisions shared by plot renderers."""

from __future__ import annotations

from dataclasses import dataclass, field
from collections.abc import Iterator
from math import ceil, floor, isclose, isfinite, log10

from vibrational_finder.core.models import SignalKind


@dataclass(slots=True)
class PlotViewSettings:
    title_visible: bool = True
    title_text: str = "Raman Phase Finder: spectrum and candidate markers"
    title_font_size: int = 13
    title_color: str = "#111111"
    aspect_ratio: float | None = None
    custom_aspect_width: float = 4.0
    custom_aspect_height: float = 2.0
    plot_background: str = "#ffffff"
    plot_border_visible: bool = True
    plot_border_color: str = "#111111"
    plot_border_width: int = 1
    label_font_size: int = 12
    tick_font_size: int = 10
    axis_color: str = "#111111"
    axis_width: float = 1.2
    tick_length: int = 5
    x_major_tick_spacing: float = 0.0
    x_minor_tick_spacing: float = 0.0
    y_major_tick_spacing: float = 0.0
    y_minor_tick_spacing: float = 0.0
    x_display_unit: str = "cm-1"
    bottom_axis_visible: bool = True
    bottom_axis_values_visible: bool = True
    bottom_axis_label_visible: bool = True
    bottom_axis_scale: str = "wavenumber"
    bottom_axis_label: str = "Wavenumber"
    bottom_axis_unit: str = "cm-1"
    top_axis_visible: bool = False
    top_axis_values_visible: bool = True
    top_axis_label_visible: bool = True
    top_axis_scale: str = "wavenumber"
    top_axis_label: str = "Wavenumber"
    top_axis_unit: str = "cm-1"
    left_axis_visible: bool = True
    left_axis_values_visible: bool = True
    left_axis_label_visible: bool = True
    left_axis_label: str = "Intensity"
    left_axis_unit: str = "a.u."
    right_axis_visible: bool = False
    right_axis_values_visible: bool = True
    right_axis_label_visible: bool = True
    right_axis_label: str = "Intensity"
    right_axis_unit: str = "a.u."
    grid_visible: bool = True
    grid_color: str = "#8f969e"
    grid_width: float = 0.7
    grid_alpha: float = 0.18
    legend_visible: bool = True
    legend_font_size: int = 10
    legend_color: str = "#111111"
    multi_phase_legend_mode: str = "common"
    phase_names_visible: bool = True
    legend_examples: bool = False
    mode_legend_visible: bool = False
    label_density: str = "auto"
    label_offsets: dict = field(default_factory=dict)
    label_symmetry: bool = True
    cursor_vertical_line_visible: bool = False
    hkl_labels_visible: bool = False
    layer_observed_visible: bool = True
    layer_preview_peak_positions_visible: bool = True
    layer_total_profile_visible: bool = True
    layer_phase_profiles_visible: bool = True
    layer_background_visible: bool = True
    layer_phase_ticks_visible: bool = True
    layer_reference_bottom_ticks_visible: bool = True
    layer_reference_mode_labels_visible: bool = True
    layer_reference_assignment_labels_visible: bool = False
    layer_coverage_markers_visible: bool = True
    layer_peak_labels_visible: bool = False
    layer_unknown_peaks_visible: bool = True
    observed_color: str = "#202124"
    calculated_color: str = "#0b8043"
    background_color: str = "#9aa0a6"
    reference_color: str = "#1a73e8"
    observed_width: float = 1.35
    calculated_width: float = 1.6
    marker_size: int = 7
    marker_shape: str = "Circle"


_MARKER_SYMBOLS = {
    "Circle": "o",
    "Triangle": "t",
    "Diamond": "d",
    "Square": "s",
}


@dataclass(slots=True)
class PlotLineStyle:
    width: float = 1.5
    color: str | None = None


@dataclass(slots=True)
class PlotMarkerStyle:
    size: int = 8
    symbol: str = "o"
    unknown_symbol: str = "t"


@dataclass(slots=True)
class PlotStyle:
    observed: PlotLineStyle = field(default_factory=lambda: PlotLineStyle(width=1.35))
    calculated: PlotLineStyle = field(default_factory=lambda: PlotLineStyle(width=1.9, color="#0b8043"))
    phase: PlotLineStyle = field(default_factory=lambda: PlotLineStyle(width=1.5))
    background: PlotLineStyle = field(default_factory=lambda: PlotLineStyle(width=1.2, color="#9aa0a6"))
    reference: PlotLineStyle = field(default_factory=lambda: PlotLineStyle(width=1.7, color="#1a73e8"))
    stick: PlotLineStyle = field(default_factory=lambda: PlotLineStyle(width=3.0))
    marker: PlotMarkerStyle = field(default_factory=lambda: PlotMarkerStyle(size=8))


def plot_style_from_view_settings(settings: PlotViewSettings) -> PlotStyle:
    marker_symbol = _MARKER_SYMBOLS.get(settings.marker_shape, "o")
    return PlotStyle(
        observed=PlotLineStyle(width=settings.observed_width, color=settings.observed_color),
        calculated=PlotLineStyle(width=settings.calculated_width, color=settings.calculated_color),
        phase=PlotLineStyle(width=max(settings.calculated_width - 0.1, 0.5)),
        background=PlotLineStyle(width=max(settings.calculated_width - 0.7, 0.5), color=settings.background_color),
        reference=PlotLineStyle(width=settings.calculated_width, color=settings.reference_color),
        stick=PlotLineStyle(width=max(settings.calculated_width + 1.1, 0.5)),
        marker=PlotMarkerStyle(size=settings.marker_size, symbol=marker_symbol),
    )


def finder_plot_defaults() -> PlotViewSettings:
    return PlotViewSettings(
        title_text="", plot_border_visible=False, grid_visible=False,
        bottom_axis_label="", bottom_axis_unit="", top_axis_label="", top_axis_unit="",
        left_axis_label="", left_axis_unit="", right_axis_label="", right_axis_unit="",
        layer_coverage_markers_visible=False, observed_color="",
        observed_width=1.6, calculated_width=1.4, marker_size=8,
    )


@dataclass(frozen=True, slots=True)
class PlotAxisLabel:
    text: str
    units: str
    wavelength_context: tuple[SignalKind, float] | None = None


def plot_axis_label(
    settings: PlotViewSettings, axis: str, *, x_label: str, y_label: str, y_unit: str, x_unit: str = "cm⁻¹",
    wavelength_context: tuple[SignalKind, float] | None = None,
) -> PlotAxisLabel:
    """Resolve the axis text and display scale without configuring a widget."""
    configured_label = getattr(settings, f"{axis}_axis_label")
    if axis not in {"bottom", "top"}:
        return PlotAxisLabel(configured_label or y_label, getattr(settings, f"{axis}_axis_unit") or y_unit)
    context = wavelength_context if getattr(settings, f"{axis}_axis_scale") == "nm" else None
    if context is None:
        return PlotAxisLabel(configured_label or x_label, "cm⁻¹" if is_wavenumber_unit(x_unit) else x_unit)
    label = configured_label or ("Scattered wavelength" if context[0] == SignalKind.RAMAN else "Wavelength")
    return PlotAxisLabel(label, "nm", context)


def plot_axis_tick_spacing(settings: PlotViewSettings, axis: str) -> list[tuple[float, int]] | None:
    """Return unique, descending positive spacings, or use automatic ticks."""
    major, minor = ((settings.x_major_tick_spacing, settings.x_minor_tick_spacing) if axis in {"bottom", "top"}
                    else (settings.y_major_tick_spacing, settings.y_minor_tick_spacing))
    steps = sorted({step for step in (major, minor) if isfinite(step) and step > 0}, reverse=True)
    return [(step, 0) for step in steps] if steps else None


def _ticks(lo: float, hi: float, target: int) -> Iterator[float]:
    raw = (hi - lo) / max(1, target)
    if raw <= 0 or not isfinite(raw):
        return
    decade = 10.0 ** floor(log10(raw))
    if decade == 0:
        return
    interval = next(factor * decade for factor in (1, 2, 2.5, 5, 10) if factor * decade >= raw)
    for i in range(ceil(lo / interval), floor(hi / interval) + 1):
        yield i * interval


def plot_tick_levels(settings, axis, low, high, pixels):
    steps = plot_axis_tick_spacing(settings, axis)
    if not steps:
        yield from ((value, True) for value in _ticks(low, high, pixels // 76))
        return
    used = set()
    for index, (step, _) in enumerate(steps):
        # Drawing ticks denser than physical pixels can dominate panning time.
        if high - low > step * max(2, pixels // 2):
            continue
        for n in range(ceil(low / step), floor(high / step) + 1):
            value = n * step
            key = round(value, 10)
            if key not in used:
                used.add(key)
                yield value, index == 0


def is_wavenumber_unit(unit: str) -> bool:
    return unit.strip().lower().replace(" ", "") in {"cm-1", "cm⁻¹", "cm^-1", "1/cm"}


def _laser_nm(metadata) -> float:
    try:
        value = float(str(metadata.get("laser_nm", "")).strip().lower().removesuffix("nm").strip().replace(",", "."))
    except ValueError:
        return 0.
    return value if isfinite(value) and value > 0 else 0.


def plot_wavelength_context(spectra, metadata) -> tuple[SignalKind, float] | None:
    if not spectra or not all(is_wavenumber_unit(spectrum.x_unit) for spectrum in spectra):
        return None
    kind = spectra[0].kind
    if any(spectrum.kind != kind for spectrum in spectra):
        return None
    if kind == SignalKind.FTIR:
        return kind, 0.
    if kind == SignalKind.RAMAN:
        lasers = [_laser_nm(metadata.get(spectrum.id, {})) for spectrum in spectra]
        if lasers[0] > 0 and all(laser > 0 and isclose(laser, lasers[0], rel_tol=0, abs_tol=.01) for laser in lasers):
            return kind, lasers[0]
    return None


def plot_axis_value(value: float, context: tuple[SignalKind, float] | None = None) -> float | None:
    if context is None:
        return value
    kind, laser = context
    wavenumber = 1.e7 / laser - value if kind == SignalKind.RAMAN else value
    if wavenumber <= 0. or not isfinite(wavenumber):
        return None
    wavelength = 1.e7 / wavenumber
    return wavelength if isfinite(wavelength) else None


def wavelength_tick_labels(values, spacing: float, context: tuple[SignalKind, float]) -> list[str]:
    wavelengths = [plot_axis_value(value, context) for value in values]
    adjacent = [plot_axis_value(value + abs(spacing), context) for value in values]
    deltas = [abs(a - b) for a, b in zip(wavelengths, adjacent) if a is not None and b is not None and a != b]
    precision = min(8, max(2, ceil(-log10(min(deltas))) + 1)) if deltas else 2
    return [f"{value:.{precision}f}".rstrip("0").rstrip(".") if value is not None else "" for value in wavelengths]
