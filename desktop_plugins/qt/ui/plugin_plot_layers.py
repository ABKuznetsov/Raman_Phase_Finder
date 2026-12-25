"""Host-rendered plugin annotations scoped to the current native spectrum plot."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, QPointF
from PySide6.QtGui import QColor, QTextCursor

from vibrational_finder.plot_export.metadata import tag_canvas_item
from vibrational_finder.plot_model import CanvasLayer
from vibrational_finder.interface_model.plugin_presentation import PlotTableSelection, ROW_HIGHLIGHT, plot_label_text
from vibrational_finder.band_plot import place_mode_label
from vibrational_finder.plot_view_commands import resolve_plot_view_settings
from vibrational_finder.plugin_api.ui import ColorRGB, PlotLayerData

if TYPE_CHECKING:
    from vibrational_finder.models import ObservedSpectrum
    from vibrational_finder.project_state import VibrationalProjectState


_INVALID_XML_TEXT = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _color(hint: ColorRGB | None) -> QColor:
    return QColor("#7874bd") if hint is None else QColor(hint.red, hint.green, hint.blue)


class _StandaloneGroup(pg.ItemGroup):
    """Only unbound previews contribute to the empty plot's navigation range."""
    def __init__(self, data):
        super().__init__()
        x = [p[0] for curve in data.curves for p in curve.points] + [m.x for m in data.markers]
        y = [p[1] for curve in data.curves for p in curve.points] + [m.y for m in data.markers if m.y is not None]
        top_pad = .09 * (max(y) - min(y)) if y and data.labels else 0.
        self._limits = ((min(x), max(x)) if x else (None, None), (min(y), max(y) + top_pad) if y else (0., 1.))

    def dataBounds(self, ax, frac=1.0, orthoRange=None):
        return self._limits[ax]


def _render(layer_id: str, data: PlotLayerData) -> pg.ItemGroup:
    # PlotItem sees only the group; its child curves/markers never enter
    # listDataItems(), native plot analysis, legends, or autorange.
    group = _StandaloneGroup(data) if data.standalone else pg.ItemGroup()
    group.setEnabled(False)
    group.setZValue(12)
    # Native redraw detaches this group from the scene. Keep Python ownership
    # across that gap or PySide can collect unreferenced curves and markers.
    group.render_items = []

    def add(item, object_id: str) -> None:
        tag_canvas_item(item, layer=CanvasLayer.PLUGIN_OVERLAY, owner_id=layer_id, object_id=object_id)
        group.addItem(item)
        group.render_items.append(item)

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
    group.row_labels = [item for item, key in labels if key.startswith("label-")]
    group.mode_labels = [(item, label) for item, label in zip(group.row_labels, data.labels) if label.mode]
    return group


class PluginPlotLayers:
    """Keep approved presentation items separate from the scientific traces."""

    def __init__(self, plot: pg.PlotWidget, on_pick=None) -> None:
        self._plot = plot
        self._project: VibrationalProjectState | None = None
        self._spectrum: ObservedSpectrum | None = None
        self._layers: dict[str, pg.ItemGroup] = {}
        self._selections = {}
        self._on_pick = on_pick
        self._settings = resolve_plot_view_settings({})
        plot.getViewBox().sigRangeChanged.connect(self._position_labels)
        plot.getViewBox().sigResized.connect(self._position_labels)
        if on_pick is not None:
            plot.scene().sigMouseClicked.connect(self._clicked)

    def detach_table(self, panel_id):
        for key, (selection, line, dot) in tuple(self._selections.items()):
            if selection.table.panel_id == panel_id:
                line.hide()
                dot.hide()
                del self._selections[key]

    def bind_table(self, table):
        self.detach_table(table.panel_id)
        key = table.plot_layer_id
        if not table.plot_points or key not in self._layers:
            return
        group = self._layers[key]
        line = pg.InfiniteLine(angle=90, movable=False,
                               pen=pg.mkPen(ROW_HIGHLIGHT, width=1.5, style=Qt.PenStyle.DashLine))
        dot = pg.ScatterPlotItem(size=11, pen=pg.mkPen("w", width=1.5), brush=pg.mkBrush(ROW_HIGHLIGHT))
        for i, item in enumerate((line, dot)):
            tag_canvas_item(item, layer=CanvasLayer.CURSOR, owner_id=key, object_id=f"selected-row-{i}")
            item.setZValue(3 + i)
            item.hide()
            group.addItem(item)
        self._selections[key] = PlotTableSelection(table), line, dot

    def select_row(self, table, index, hidden=frozenset()):
        link = self._selections.get(table.plot_layer_id)
        if link is None or link[0].table is not table:
            return
        selection, line, dot = link
        if not selection.select(index, hidden):
            line.hide()
            dot.hide()
            return
        point = selection.point
        line.setValue(point.x)
        line.show()
        dot.setVisible(point.y is not None)
        if point.y is not None:
            dot.setData([point.x], [point.y])

    def update_labels(self):
        ui = getattr(self._project, "ui", None)
        self._settings = resolve_plot_view_settings(getattr(ui, "plot_view_settings", {}))
        for group in self._layers.values():
            for item, label in group.mode_labels:
                text = plot_label_text(label, self._settings)
                if text != item.toPlainText():
                    item.setText(text)
                    if "\n" in text:
                        cursor = QTextCursor(item.textItem.document())
                        cursor.select(QTextCursor.SelectionType.Document)
                        block = cursor.blockFormat()
                        block.setAlignment(Qt.AlignmentFlag.AlignHCenter)
                        cursor.setBlockFormat(block)
        self._position_labels()

    def _position_labels(self, *_):
        if not self._layers:
            return
        view = self._plot.getViewBox()
        box = view.sceneBoundingRect()
        bounds = (box.left(), box.top(), box.right(), box.bottom())
        occupied = []
        for group in self._layers.values():
            if group not in self._plot.plotItem.items:
                continue
            for item, label in group.mode_labels:
                pos = view.mapViewToScene(QPointF(label.x, label.y))
                rect = item.boundingRect()
                placed = item.toPlainText() and place_mode_label(
                    (pos.x(), pos.y()), (rect.width(), rect.height()), bounds, occupied)
                item.setVisible(bool(placed))
                if placed:
                    x1, _, x2, y2 = placed[0]
                    item.setPos(view.mapSceneToView(QPointF((x1+x2)/2, y2)))

    def _clicked(self, event):
        if not self._selections or event.button() != Qt.MouseButton.LeftButton or event.isAccepted():
            return
        pos = event.scenePos()
        location = self._plot._band_point(pos)
        if location is None or location[1] is not None:
            return
        view = self._plot.getViewBox()

        def project(x, y):
            p = view.mapViewToScene(QPointF(x, 0. if y is None else y))
            return p.x(), None if y is None else p.y()

        for key, (selection, _, _) in reversed(self._selections.items()):
            group = self._layers[key]
            if group not in self._plot.plotItem.items or not group.isVisible():
                continue
            label = next((i for i, item in enumerate(group.row_labels)
                          if item.isVisible() and item.sceneBoundingRect().contains(pos)), None)
            index = selection.pick(selection.candidates(pos.x(), pos.y(), project, label))
            if index is not None and self._on_pick(selection.table, index):
                event.accept()
                return

    def set_layer(
        self, layer_id: str, data: PlotLayerData, *,
        project: VibrationalProjectState, spectrum: ObservedSpectrum | None,
    ) -> None:
        """Replace one layer with host-owned scene items after host validation."""
        units = ("cm-1", "a.u.") if spectrum is None else (spectrum.x_unit, spectrum.y_unit)
        if data.standalone is not (spectrum is None) or (data.x_unit, data.y_unit) != units:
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
        if project is not self._project or spectrum is not self._spectrum:
            self.clear()
            return
        show = (
            (spectrum is None or native_view)
            and getattr(self._plot, "_vibrational_spectrum_id", None) == getattr(spectrum, "id", None)
            and not getattr(self._plot, "_vibrational_is_preview", False)
            and not self._plot.getAxis("bottom").logMode and not self._plot.getAxis("left").logMode
        )
        for item in self._layers.values():
            if not show:
                self._plot.removeItem(item)
            elif item not in self._plot.plotItem.items:
                self._plot.addItem(item, ignoreBounds=True)
        if spectrum is None and self._layers and hasattr(self._plot, "refresh_navigation"):
            self._plot.refresh_navigation()
        self.update_labels()

    def remove_layer(self, layer_id: str) -> None:
        self._selections.pop(layer_id, None)
        item = self._layers.pop(layer_id, None)
        if item is not None:
            self._plot.removeItem(item)
            if isinstance(item, _StandaloneGroup) and hasattr(self._plot, "refresh_navigation"):
                self._plot.refresh_navigation()

    def clear(self) -> None:
        for key in tuple(self._layers):
            self.remove_layer(key)
        self._project = None
        self._spectrum = None
