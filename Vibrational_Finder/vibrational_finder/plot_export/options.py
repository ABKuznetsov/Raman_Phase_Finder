from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path


class PlotExportFormat(StrEnum):
    SVG = "svg"
    PDF = "pdf"
    PNG = "png"
    JPG = "jpg"


class SvgTextMode(StrEnum):
    EDITABLE = "editable"
    CURVES = "curves"


FORMAT_LABELS = {
    PlotExportFormat.SVG: "SVG — layered vector",
    PlotExportFormat.PDF: "PDF — vector",
    PlotExportFormat.PNG: "PNG — lossless raster",
    PlotExportFormat.JPG: "JPG — lossy raster",
}
FORMAT_FILTERS = {
    PlotExportFormat.SVG: ("Layered SVG", (".svg",)),
    PlotExportFormat.PDF: ("Vector PDF", (".pdf",)),
    PlotExportFormat.PNG: ("PNG image", (".png",)),
    PlotExportFormat.JPG: ("JPEG image", (".jpg", ".jpeg")),
}
FORMAT_HINTS = {
    PlotExportFormat.SVG: "Canvas geometry and physical size are preserved, with scientific objects kept in named layers.",
    PlotExportFormat.PDF: "Vector PDF with the exact physical page size.",
    PlotExportFormat.PNG: "Lossless raster rendered directly at the final resolution.",
    PlotExportFormat.JPG: "Lossy raster rendered directly at the final resolution.",
}
TEXT_MODE_LABELS = {
    SvgTextMode.EDITABLE: "Keep text editable",
    SvgTextMode.CURVES: "Convert text to curves",
}
RASTER = frozenset((PlotExportFormat.PNG, PlotExportFormat.JPG))
WIDTH_RANGE_MM = (1., 2000.)
DPI_RANGE = (72, 2400)
QUALITY_RANGE = (1, 100)
CANVAS_DPI = 96.


def figure_destination(name: str, format: PlotExportFormat) -> Path:
    suffixes = FORMAT_FILTERS[format][1]
    if Path(name).suffix.lower() not in suffixes:
        name += suffixes[0]
    return Path(name)


@dataclass(frozen=True, slots=True)
class PlotExportOptions:
    format: PlotExportFormat
    width_mm: float
    height_mm: float
    dpi: int = 600
    jpeg_quality: int = 95
    svg_text_mode: SvgTextMode = SvgTextMode.EDITABLE

    def __post_init__(self) -> None:
        object.__setattr__(self, "format", PlotExportFormat(self.format))
        object.__setattr__(self, "svg_text_mode", SvgTextMode(self.svg_text_mode))
        for field_name in ("width_mm", "height_mm"):
            value = float(getattr(self, field_name))
            if not math.isfinite(value) or value <= 0.0:
                raise ValueError(f"{field_name} must be a finite positive number")
            object.__setattr__(self, field_name, value)
        if type(self.dpi) is not int or not DPI_RANGE[0] <= self.dpi <= DPI_RANGE[1]:
            raise ValueError("dpi must be between 72 and 2400")
        if type(self.jpeg_quality) is not int or not QUALITY_RANGE[0] <= self.jpeg_quality <= QUALITY_RANGE[1]:
            raise ValueError("jpeg_quality must be between 1 and 100")

    @classmethod
    def for_canvas(
        cls,
        format: PlotExportFormat,
        *,
        canvas_width_px: int,
        canvas_height_px: int,
        width_mm: float | None = None,
        dpi: int = 600,
        jpeg_quality: int = 95,
        svg_text_mode: SvgTextMode = SvgTextMode.EDITABLE,
    ) -> PlotExportOptions:
        if canvas_width_px <= 0:
            raise ValueError("canvas_width_px must be positive")
        if canvas_height_px <= 0:
            raise ValueError("canvas_height_px must be positive")
        target_width_mm = float(width_mm) if width_mm is not None else canvas_width_px / CANVAS_DPI * 25.4
        target_height_mm = target_width_mm * canvas_height_px / canvas_width_px
        return cls(
            format=format,
            width_mm=target_width_mm,
            height_mm=target_height_mm,
            dpi=dpi,
            jpeg_quality=jpeg_quality,
            svg_text_mode=svg_text_mode,
        )

    def pixel_size(self) -> tuple[int, int]:
        pixels_per_mm = self.dpi / 25.4
        return (
            max(1, round(self.width_mm * pixels_per_mm)),
            max(1, round(self.height_mm * pixels_per_mm)),
        )
