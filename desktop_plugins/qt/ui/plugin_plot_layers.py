"""Host-rendered plugin annotations scoped to the current native spectrum plot."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor

from vibrational_finder.plot_export.metadata import tag_canvas_item
from vibrational_finder.plot_model import CanvasLayer
from vibrational_finder.plugin_api.ui import ColorRGB, PlotLayerData

if TYPE_CHECKING:
    from vibrational_finder.models import ObservedSpectrum
    from vibrational_finder.project_state import VibrationalProjectState


_INVALID_XML_TEXT = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _color(hint: ColorRGB | None) -> QColor:
    return QColor("#7874bd") if hint is None else QColor(hint.red, hint.green, hint.blue)


def _render(layer_id: str, data: PlotLayerData) -> pg.ItemGroup:
    # PlotItem sees only the group; its child curves/markers never enter
    # listDataItems(), native plot analysis, legends, or autorange.
    group = pg.ItemGroup()
    group.setEnabled(False)
    group.setZValue(12)

    def add(item, object_id: str) -> None:
        tag_canvas_item(item, layer=CanvasLayer.PLUGIN_OVERLAY, owner_id=layer_id, object_id=object_id)
        group.addItem(item)

    labels = []

    def label(text: str, x: float, y: float, color: QColor, object_id: str) -> None:
        item = pg.TextItem(text=_INVALID_XML_TEXT.sub("�", text), color=color, anchor=(.5, 1))
        item.setPos(x, y)
        labels.append((item, object_id))

    for index, curve in enumerate(data.curves):
        if not curve.points:
            continue
        # A new array owns the display coordinates; neither the plugin's
        # payload nor the observed spectrum supplies view-owned storage.
        xy = np.array(curve.points, dtype=float, copy=True)
        color = _color(curve.color)
        add(pg.PlotCurveItem(x=xy[:, 0], y=xy[:, 1], pen=pg.mkPen(color, width=1.5)), f"curve-{index}")
        if curve.label:
            label(curve.label, *xy[-1], color, f"curve-label-{index}")

    spots = []
    for index, marker in enumerate(data.markers):
        color = _color(marker.color)
        if marker.y is None:
            # InfLineLabel internally calls str.format(); braced text from
            # a plugin is literal, like the text of the other Qt labels.
            literal = _INVALID_XML_TEXT.sub("�", marker.label).replace("{", "{{").replace("}", "}}")
            add(pg.InfiniteLine(
                pos=marker.x, angle=90, pen=pg.mkPen(color, width=1, style=Qt.PenStyle.DashLine),
                label=literal or None, labelOpts={"color": color, "position": .95},
            ), f"line-marker-{index}")
        else:
            spots.append({"pos": (marker.x, marker.y), "brush": pg.mkBrush(color)})
            if marker.label:
                label(marker.label, marker.x, marker.y, color, f"marker-label-{index}")
    if spots:
        add(pg.ScatterPlotItem(spots=spots, size=7, pen=None), "point-markers")

    for index, annotation in enumerate(data.labels):
        label(annotation.text, annotation.x, annotation.y, _color(annotation.color), f"label-{index}")
    for item, object_id in labels:
        add(item, object_id)
    return group


class PluginPlotLayers:
    """Keep approved presentation items separate from the scientific traces."""

    def __init__(self, plot: pg.PlotWidget) -> None:
        self._plot = plot
        self._project: VibrationalProjectState | None = None
        self._spectrum: ObservedSpectrum | None = None
        self._layers: dict[str, pg.ItemGroup] = {}

    def set_layer(
        self, layer_id: str, data: PlotLayerData, *,
        project: VibrationalProjectState, spectrum: ObservedSpectrum,
    ) -> None:
        """Replace one layer with host-owned scene items after host validation."""
        if (data.x_unit, data.y_unit) != (spectrum.x_unit, spectrum.y_unit):
            raise ValueError("A plugin plot layer must use the active spectrum's units.")
        if project is not self._project or spectrum is not self._spectrum:
            self.clear()
            self._project, self._spectrum = project, spectrum
        group = _render(layer_id, data)
        self.remove_layer(layer_id)
        self._layers[layer_id] = group

    def redraw(
        self, *, project: VibrationalProjectState, spectrum: ObservedSpectrum | None, native_view: bool,
    ) -> None:
        """Reattach after native redraw; hide instead of guessing at display transforms."""
        if spectrum is None or project is not self._project or spectrum is not self._spectrum:
            self.clear()
            return
        show = (
            native_view and getattr(self._plot, "_vibrational_spectrum_id", None) == spectrum.id
            and not getattr(self._plot, "_vibrational_is_preview", False)
            and not self._plot.getAxis("bottom").logMode and not self._plot.getAxis("left").logMode
        )
        for item in self._layers.values():
            if not show:
                self._plot.removeItem(item)
            elif item not in self._plot.plotItem.items:
                self._plot.addItem(item, ignoreBounds=True)

    def remove_layer(self, layer_id: str) -> None:
        item = self._layers.pop(layer_id, None)
        if item is not None:
            self._plot.removeItem(item)

    def clear(self) -> None:
        for item in self._layers.values():
            self._plot.removeItem(item)
        self._layers.clear()
        self._project = None
        self._spectrum = None
