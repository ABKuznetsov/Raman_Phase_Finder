from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from html import escape
from math import isfinite

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor

from vibrational_finder.interface_model.language import tr
from vibrational_finder.models import ObservedSpectrum
from vibrational_finder.plot_export.metadata import CanvasLayer, canvas_item_tag, tag_canvas_item
from vibrational_finder.plot_legends import LegendSpectrum, LegendTrace, LegendViewport, build_plot_legends, legend_box, with_mode_key
from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.plugin_api.plot_legends import PhaseLegendEntry

# Installed Qt plugins can still use the imports from before the legend model moved.
from vibrational_finder.plot_legends import REFERENCE_COLOR as REFERENCE_COLOR
from vibrational_finder.plugin_api.plot_legends import LegendSample as LegendSample


class _LegendText(pg.TextItem):
    def __init__(self, rows, entries, color, *, font_size, text_color, anchor, on_move=None) -> None:
        super().__init__("", anchor=anchor, fill=pg.mkBrush(255, 255, 255, 230),
                         border=pg.mkPen(color, width=0.8))
        self.legend_entries = tuple(entries)
        phase_html, self._swatches = _phase_html(self.legend_entries, text_color)
        if phase_html:
            rows = [*rows, phase_html]
        self.textItem.document().setDocumentMargin(3.0)
        self.setHtml(_text_box_html("<br>".join(rows), font_size))
        self.setZValue(100)
        self.natural_width = self.boundingRect().width()
        self._on_move = on_move
        self._drag_offset = None
        self.setAcceptHoverEvents(on_move is not None)

    def paint(self, painter, *args) -> None:
        super().paint(painter, *args)
        if not self._swatches:
            return
        # Inline nonbreaking spaces reserve room for native Qt graphics.
        # Draw them with the same painter as the box so SVG/PDF keep vectors.
        styles = {"dash": Qt.PenStyle.DashLine, "dot": Qt.PenStyle.DotLine}
        document = self.textItem.document()
        block = document.begin()
        painter.save()
        try:
            while block.isValid():
                layout = block.layout()
                fragments = block.begin()
                while not fragments.atEnd():
                    fragment = fragments.fragment()
                    swatch = self._swatches.get(fragment.charFormat().anchorHref())
                    if swatch is not None:
                        kind, color = swatch
                        start = fragment.position() - block.position()
                        line = layout.lineForTextPosition(start)
                        if line.isValid():
                            left, _ = line.cursorToX(start)
                            right, _ = line.cursorToX(start + fragment.length())
                            origin = self.textItem.mapToParent(layout.position())
                            y = origin.y() + line.y() + line.height() * .55
                            x = origin.x() + (left + right) / 2
                            painter.setPen(pg.mkPen(color, width=1.3, style=styles.get(kind, Qt.PenStyle.SolidLine)))
                            if kind == "marker":
                                painter.setBrush(pg.mkBrush(color))
                                painter.drawEllipse(QPointF(x, y), 3, 3)
                            elif kind == "tick":
                                painter.drawLine(QPointF(x, y - 4), QPointF(x, y + 4))
                            else:
                                painter.drawLine(QPointF(origin.x() + left + 1, y),
                                                 QPointF(origin.x() + right - 2, y))
                    fragments += 1
                block = block.next()
        finally:
            painter.restore()

    def hoverEvent(self, event) -> None:
        if self._on_move is not None:
            event.acceptDrags(Qt.MouseButton.LeftButton)

    def mouseDragEvent(self, event) -> None:
        # Same drag coordinates as the XRD legend: the item's parent is in data units.
        if self._on_move is None or event.button() != Qt.MouseButton.LeftButton:
            event.ignore()
            return
        parent = self.parentItem()
        p = parent.mapFromScene(event.scenePos()) if parent is not None else event.scenePos()
        if event.isStart() or self._drag_offset is None:
            self._drag_offset = self.pos() - p
        self.setPos(p + self._drag_offset)
        if event.isFinish():
            self._drag_offset = None
            self._on_move(float(self.pos().x()), float(self.pos().y()))
        event.accept()

    def wrap_to(self, width: float) -> None:
        width = max(1.0, width)
        wanted = width if self.natural_width > width else -1.0
        if self.textItem.textWidth() != wanted:
            self.setTextWidth(wanted)


def _phase_html(entries: Sequence[PhaseLegendEntry], text_color: str):
    entries_html = []
    swatches = {}
    for entry in entries:
        color = escape(entry.color)
        samples = []
        for sample in entry.samples:
            if sample.text:
                samples.append(f'<span style="color:{color};">{escape(sample.text)}</span>')
            else:
                href = f"sample-{len(swatches)}"
                swatches[href] = (sample.kind, entry.color)
                space = "&nbsp;" * (3 if sample.kind in {"marker", "tick"} else 5)
                samples.append(f'<a href="{href}" style="text-decoration:none;">{space}</a>')
        name = f'<span style="color:{text_color if samples else color};">{escape(tr(entry.name))}</span>'
        entries_html.append(" ".join((*samples, name)))
    return "&nbsp; ".join(entries_html), swatches


def _text_box_html(contents: str, font_size: float) -> str:
    return f'<div style="font-size:{font_size:g}pt;">{contents}</div>'


class _LegendLayer:
    def __init__(self, plot: pg.PlotWidget) -> None:
        self.plot = plot
        self.view = plot.getViewBox()
        self.items = {}
        self.traces = {}
        self.view.sigRangeChanged.connect(self.layout)
        self.view.sigResized.connect(self.layout)

    def set_contents(self, spectra, phases_by_spectrum, settings, *, multi, on_move, independent_entries) -> None:
        for item, _legend in self.items.values():
            if item in self.plot.plotItem.items:
                self.plot.removeItem(item)
        self.items.clear()
        self.traces.clear()
        chosen = QColor(str(settings.get("legend_color", "#111111")))
        text_color = chosen.name() if chosen.isValid() else "#111111"
        try:
            font_size = float(settings.get("legend_font_size", 10))
        except (TypeError, ValueError, OverflowError):
            font_size = 10.0
        font_size = min(32.0, max(6.0, font_size)) if isfinite(font_size) else 10.0
        observed = {}
        for item in self.plot.listDataItems():
            tag = canvas_item_tag(item)
            if tag is None or not item.isVisible():
                continue
            if (tag.object_id or "").startswith("subtraction-experiment-"):
                observed.setdefault(tag.owner_id, item)
            elif tag.layer == CanvasLayer.OBSERVED or (tag.object_id or "").startswith("subtraction-residual-"):
                observed[tag.owner_id] = item

        inputs = []
        for spectrum in spectra:
            trace = observed.get(spectrum.id)
            color = pg.mkPen(trace.opts["pen"]).color().name() if trace is not None else text_color
            inputs.append(LegendSpectrum(spectrum.id, spectrum.name, color, trace is not None))
        legends = build_plot_legends(inputs, phases_by_spectrum, settings, multi=multi,
                                     independent_entries=independent_entries)
        annotations = (item._band_annotation for item in self.plot.plotItem.items
                       if getattr(item, "_band_annotation", None) is not None and canvas_item_tag(item).exportable)
        legends = with_mode_key(legends, annotations, settings)
        if not legends:
            return

        for spectrum in spectra:
            trace = observed.get(spectrum.id)
            if trace is None:
                continue
            x, y = (np.asarray(values, dtype=float) for values in trace.getData())
            finite = np.isfinite(x) & np.isfinite(y)
            x, y = x[finite], y[finite]
            if y.size:
                order = np.argsort(x, kind="stable")
                self.traces[spectrum.id] = LegendTrace(x[order], y[order], float(y.min()))

        for legend in legends:
            rows = [f'<span style="color:{legend.color}; font-weight:600;">{escape(legend.title)}</span>'] if legend.title else []
            if rows and legend.symbols:
                rows[0] += "  " + " ".join(f'<span style="color:{escape(c)};">●</span>' for c, _ in legend.symbols)
            drag = None if on_move is None else lambda x, y, target=legend.target: self._move(target, x, y, on_move)
            item = _LegendText(rows, legend.phases, legend.color, font_size=font_size, text_color=text_color,
                               anchor=legend.anchor, on_move=drag)
            object_id = "common-phase-legend" if legend.spectrum_id is None else f"spectrum-legend-{legend.spectrum_id}"
            if legend.target.id == "modes":
                object_id = "mode-legend"
            tag_canvas_item(item, layer=CanvasLayer.LEGEND, owner_id=legend.spectrum_id, object_id=object_id)
            self.items[legend.target] = (item, legend)
            self.plot.addItem(item, ignoreBounds=True)
        self.layout()

    def _move(self, target, x, y, callback) -> None:
        from vibrational_finder.ui.vibrational_plot import layout_band_annotations

        if target in self.items and callback(target, x, y):
            item, legend = self.items[target]
            self.items[target] = (item, replace(legend, position=(x, y)))
        self.layout()
        layout_band_annotations(self.plot)

    def layout(self, *_args) -> None:
        bounds = self.view.sceneBoundingRect()
        if bounds.isEmpty():
            return
        viewport = LegendViewport((bounds.left(), bounds.top(), bounds.right(), bounds.bottom()),
                                  tuple(map(tuple, self.view.viewRange())))
        occupied = []
        traces = tuple(self.traces.values())
        boxes = sorted(self.items.values(), key=lambda box: (box[1].spectrum_id is not None, box[1].position is None))
        for item, legend in boxes:
            if item not in self.plot.plotItem.items or item._drag_offset is not None:
                continue
            item.wrap_to(bounds.width() * .78)
            size = item.boundingRect().size().toTuple()
            trace = self.traces.get(legend.spectrum_id)
            rect = legend_box(viewport, legend, size, occupied, traces, trace.baseline if trace else None)
            item.setVisible(rect is not None)
            if rect is not None:
                occupied.append(rect)
                ax, ay = legend.anchor
                x, y = viewport.data(rect[0] + size[0] * ax, rect[1] + size[1] * ay)
                item.setPos(x, y)

def show_spectrum_legends(
    plot: pg.PlotWidget,
    spectra: Sequence[ObservedSpectrum],
    phases_by_spectrum: Mapping[str, Sequence[PhaseLegendEntry]],
    *,
    settings: Mapping[str, object],
    multi: bool = False,
    on_move: Callable[[ArtifactRef, float, float], bool] | None = None,
    independent_entries: Sequence[PhaseLegendEntry] = (),
) -> None:
    layer = getattr(plot, "_spectrum_legend_layer", None)
    if layer is None:
        layer = plot._spectrum_legend_layer = _LegendLayer(plot)
    layer.set_contents(spectra, phases_by_spectrum, settings, multi=multi, on_move=on_move,
                       independent_entries=independent_entries)
