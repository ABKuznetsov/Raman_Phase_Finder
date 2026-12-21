from __future__ import annotations

from vibrational_finder.plot_settings import (
    PlotLineStyle as PlotLineStyle,
    PlotMarkerStyle as PlotMarkerStyle,
    PlotStyle as PlotStyle,
)
from vibrational_finder.ui.theme import theme_colors


def plot_shell_colors(dark: bool = False) -> dict[str, str]:
    colors = theme_colors(dark)
    return {
        "canvas": "#d7dadd",
        "plot_background": "#ffffff",
        "axis": "#111111",
        "border": colors["border"],
    }
