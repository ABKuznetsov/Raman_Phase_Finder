"""Shared publication options with optional Qt scene exporters."""

from importlib import import_module

from .metadata import (
    CANVAS_LAYER_ORDER,
    CanvasItemTag,
    CanvasLayer,
    canvas_item_tag,
    stable_svg_id,
    tag_canvas_item,
)
from .options import PlotExportFormat, PlotExportOptions, SvgTextMode

__all__ = [
    "CANVAS_LAYER_ORDER",
    "CanvasItemTag",
    "CanvasLayer",
    "CanvasItemSnapshot",
    "FrozenCanvas",
    "LayeredSvgExporter",
    "PlotExportFormat",
    "PlotExportOptions",
    "SvgTextMode",
    "UnmarkedCanvasItemError",
    "canvas_item_tag",
    "export_frozen_canvas",
    "freeze_canvas",
    "render_raster",
    "stable_svg_id",
    "tag_canvas_item",
    "write_vector_pdf",
]

_QT_EXPORTERS = {
    "CanvasItemSnapshot": ".snapshot",
    "FrozenCanvas": ".snapshot",
    "UnmarkedCanvasItemError": ".snapshot",
    "freeze_canvas": ".snapshot",
    "LayeredSvgExporter": ".svg_exporter",
    "export_frozen_canvas": ".paint_exporter",
    "render_raster": ".paint_exporter",
    "write_vector_pdf": ".paint_exporter",
}


def __getattr__(name: str):
    module = _QT_EXPORTERS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module, __name__), name)
    globals()[name] = value
    return value
