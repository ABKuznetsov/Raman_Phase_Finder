"""Display preferences and style decisions shared by plot renderers."""

from __future__ import annotations

from dataclasses import dataclass, field
from math import isfinite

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
    multi_phase_legend_mode: str = "individual"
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
    settings: PlotViewSettings, axis: str, *, x_label: str, y_label: str, y_unit: str,
    wavelength_context: tuple[SignalKind, float] | None = None,
) -> PlotAxisLabel:
    """Resolve the axis text and display scale without configuring a widget."""
    configured_label = getattr(settings, f"{axis}_axis_label")
    if axis not in {"bottom", "top"}:
        return PlotAxisLabel(configured_label or y_label, getattr(settings, f"{axis}_axis_unit") or y_unit)
    context = wavelength_context if getattr(settings, f"{axis}_axis_scale") == "nm" else None
    if context is None:
        return PlotAxisLabel(configured_label or x_label, "cm⁻¹")
    label = configured_label or ("Scattered wavelength" if context[0] == SignalKind.RAMAN else "Wavelength")
    return PlotAxisLabel(label, "nm", context)


def plot_axis_tick_spacing(settings: PlotViewSettings, axis: str) -> list[tuple[float, int]] | None:
    """Return unique, descending positive spacings, or use automatic ticks."""
    major, minor = ((settings.x_major_tick_spacing, settings.x_minor_tick_spacing) if axis in {"bottom", "top"}
                    else (settings.y_major_tick_spacing, settings.y_minor_tick_spacing))
    steps = sorted({step for step in (major, minor) if isfinite(step) and step > 0}, reverse=True)
    return [(step, 0) for step in steps] if steps else None
