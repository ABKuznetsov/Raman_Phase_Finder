"""Map backend-neutral spectrum plot primitives to the existing Qt canvas."""

from __future__ import annotations

from collections.abc import Callable, Iterable

import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtGui import QPainterPath

from vibrational_finder.plot_export.metadata import tag_canvas_item
from vibrational_finder.plot_model import PlotCurve, PlotItem, PlotLabel, PlotMarkers, PlotPen


_PEN_STYLES = {
    "solid": Qt.PenStyle.SolidLine,
    "dash": Qt.PenStyle.DashLine,
    "dot": Qt.PenStyle.DotLine,
}


def _pen(spec: PlotPen):
    return pg.mkPen(spec.color, width=spec.width, style=_PEN_STYLES[spec.style])


def render_plot_items(
    plot: pg.PlotWidget, items: Iterable[PlotItem], *,
    on_band_selected: Callable[[int], None] | None = None,
) -> None:
    tick = None
    for spec in items:
        data_item = isinstance(spec, PlotCurve) and spec.data_item
        if isinstance(spec, PlotCurve):
            opts = {"pen": _pen(spec.pen)}
            if spec.name is not None:
                opts["name"] = spec.name
            if spec.connect is not None:
                opts["connect"] = spec.connect
            if data_item:
                item = plot.plot(spec.x, spec.y, **opts)
            else:
                item = pg.PlotCurveItem(spec.x, spec.y, **opts)
        elif isinstance(spec, PlotMarkers):
            symbol = spec.symbol
            if symbol == "tick":
                if tick is None:
                    tick = QPainterPath()
                    tick.moveTo(0, -.5)
                    tick.lineTo(0, .5)
                symbol = tick
            opts = {"symbol": symbol, "size": spec.size, "pen": _pen(spec.pen)}
            if spec.brush is not None:
                opts["brush"] = pg.mkBrush(spec.brush)
            elif spec.symbol == "tick":
                opts["brush"] = None
            if spec.use_cache is not None:
                opts["useCache"] = spec.use_cache
            if spec.hoverable:
                opts["hoverable"] = True
            item = pg.ScatterPlotItem(spec.x, spec.y, **opts)
            if spec.band_index is not None:
                index = spec.band_index
                callback = (lambda band_index=index: on_band_selected(band_index)) if callable(on_band_selected) else lambda: None
                item._vibrational_band_index = index
                item._vibrational_select_callback = callback
                item.sigClicked.connect(lambda *_args, select=callback: select())
        else:
            item = pg.TextItem(spec.text, color=spec.color, anchor=(0.5, spec.anchor_y))
            item.textItem.document().setDocumentMargin(1)
            item._band_annotation_anchor = spec.anchor_y
            item.setPos(spec.x, spec.y)

        if not isinstance(spec, PlotLabel) and spec.z is not None:
            item.setZValue(spec.z)
        tag = spec.tag
        tag_canvas_item(item, layer=tag.layer, owner_id=tag.owner_id, object_id=tag.object_id,
                        exportable=tag.exportable)
        if not data_item:
            plot.addItem(item, ignoreBounds=isinstance(spec, PlotLabel) or spec.ignore_bounds)
