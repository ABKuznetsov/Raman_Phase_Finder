"""Map backend-neutral spectrum plot primitives to the existing Qt canvas."""

from __future__ import annotations

from collections.abc import Iterable

import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtGui import QPainterPath

from vibrational_finder.band_plot import band_label_view, label_patch
from vibrational_finder.plot_export.metadata import tag_canvas_item
from vibrational_finder.plot_model import PlotCurve, PlotItem, PlotLabel, PlotMarkers, PlotPen


_PEN_STYLES = {
    "solid": Qt.PenStyle.SolidLine,
    "dash": Qt.PenStyle.DashLine,
    "dot": Qt.PenStyle.DotLine,
}


def _pen(spec: PlotPen):
    return pg.mkPen(spec.color, width=spec.width, style=_PEN_STYLES[spec.style])


class _BandText(pg.TextItem):
    label_key = None

    def hoverEvent(self, event):
        if self.label_key and self.commit:
            event.acceptDrags(Qt.MouseButton.LeftButton)
            event.acceptClicks(Qt.MouseButton.LeftButton)

    def mouseClickEvent(self, event):
        if self.label_key and self.commit and event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            offset = None if self.label_key in self.settings.label_offsets else self.offset
            self.commit(label_patch(self.settings, self.label_key, offset))

    def mouseDragEvent(self, event):
        if not self.label_key or not self.commit or event.button() != Qt.MouseButton.LeftButton:
            event.ignore()
            return
        event.accept()
        delta = event.scenePos() - event.buttonDownScenePos()
        w, h = self.textItem.boundingRect().size().toTuple()
        dx, dy = self.offset[0] + delta.x()/h, self.offset[1] + delta.y()/h
        self.setAnchor((.5 - dx*h/w, .5 - dy))
        if event.isFinish():
            self.commit(label_patch(self.settings, self.label_key, (dx, dy)))


def render_plot_items(plot: pg.PlotWidget, items: Iterable[PlotItem]) -> None:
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
            if spec.band_target is not None:
                item._band_target = spec.band_target
                item._band_selected = spec.selected
        else:
            item = _BandText(spec.text, color=spec.color, anchor=(0.5, spec.anchor_y))
            item.textItem.document().setDocumentMargin(1)
            item._band_annotation = band_label_view(spec)
            item.setPos(spec.x, spec.y)

        if not isinstance(spec, PlotLabel) and spec.z is not None:
            item.setZValue(spec.z)
        tag = spec.tag
        tag_canvas_item(item, layer=tag.layer, owner_id=tag.owner_id, object_id=tag.object_id,
                        exportable=tag.exportable)
        if not data_item:
            plot.addItem(item, ignoreBounds=isinstance(spec, PlotLabel) or spec.ignore_bounds)
