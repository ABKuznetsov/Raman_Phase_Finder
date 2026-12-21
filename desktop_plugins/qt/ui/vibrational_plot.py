from __future__ import annotations

from collections.abc import Mapping, Sequence
from math import ceil, log10

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QEvent, QRectF, Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QLayout, QVBoxLayout, QWidget

from vibrational_finder.core.models import SignalKind
from vibrational_finder.core.phase_fit import FittedBand
from vibrational_finder.interface_model.plot_navigation import EMPTY_X, scroll_axis, zoom_axis
from vibrational_finder.models import ObservedSpectrum, SpectralBand, VibrationalMatchResult
from vibrational_finder.plot_export.metadata import canvas_item_tag, tag_canvas_item
from vibrational_finder.plot_model import CanvasLayer, LegendSample
from vibrational_finder.plot_observed import build_observed_plot, spectrum_x_limits
from vibrational_finder.plot_references import build_reference_plot
from vibrational_finder.plot_subtraction import build_subtraction_experiment, build_subtraction_plot
from vibrational_finder.ui.plot_model_renderer import render_plot_items
from vibrational_finder.units import spectral_x_to_nm


class SpectralAxisItem(pg.AxisItem):
    """Label a wavenumber-based canvas in either its native units or nm."""

    wavelength_context: tuple[SignalKind, float] | None = None

    def set_wavelength_context(self, context: tuple[SignalKind, float] | None) -> None:
        if self.wavelength_context != context:
            self.wavelength_context = context
            self.picture = None
            self.update()

    def display_values(self, values) -> np.ndarray:
        if self.wavelength_context is None:
            return np.asarray(values, dtype=float)
        kind, laser_nm = self.wavelength_context
        return spectral_x_to_nm(values, kind, laser_nm)

    def tickStrings(self, values, scale, spacing):
        if self.wavelength_context is None:
            return super().tickStrings(values, scale, spacing)
        wavelengths = self.display_values(values)
        deltas = np.abs(self.display_values(np.asarray(values, dtype=float) + abs(spacing)) - wavelengths)
        valid = deltas[np.isfinite(deltas) & (deltas > 0)]
        precision = min(8, max(2, ceil(-log10(float(valid.min()))) + 1)) if valid.size else 2
        return [f"{value:.{precision}f}".rstrip("0").rstrip(".") if np.isfinite(value) else ""
                for value in wavelengths]


class VibrationalViewBox(pg.ViewBox):
    def __init__(self) -> None:
        super().__init__(enableMenu=False)
        self.setMouseMode(pg.ViewBox.RectMode)
        self.setMouseEnabled(x=True, y=True)
        self.full_range_callback = None
        self._spectrum_x_limits: tuple[float, float] | None = None

    def set_spectrum_x_limits(self, axes: Sequence[Sequence[float]]) -> None:
        self.apply_spectrum_x_limits(spectrum_x_limits(axes))

    def apply_spectrum_x_limits(self, limits: tuple[float, float] | None) -> bool:
        limits = limits or EMPTY_X
        if self._spectrum_x_limits == limits:
            return False
        self._spectrum_x_limits = limits
        self.setLimits(xMin=limits[0], xMax=limits[1], minXRange=(limits[1] - limits[0]) * 1e-8)
        self.setXRange(*limits, padding=0)
        return True

    def navigate_x(self, scene_position, *, dx=0, dy=0, factor=None) -> None:
        axis = self.viewRange()[0]
        fraction = (self.mapSceneToView(scene_position).x() - axis[0]) / (axis[1] - axis[0])
        fraction = max(0., min(1., fraction))
        limits = self._spectrum_x_limits or EMPTY_X
        if factor is None:
            target = scroll_axis(axis, limits, fraction, self.viewPixelSize()[0], dx, dy)
        else:
            target = zoom_axis(axis, fraction, factor, limits)
        self.setXRange(*target, padding=0)

    def wheelEvent(self, event, axis=None) -> None:
        delta = event.delta() if hasattr(event, "delta") else event.angleDelta().y()
        if delta:
            self.navigate_x(event.scenePos(), factor=0.9 if delta > 0 else 1.1)
        event.accept()

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mouseDoubleClickEvent(event)
            return
        self.fit_spectrum()
        event.accept()

    def fit_spectrum(self) -> None:
        if self.full_range_callback is not None:
            self.full_range_callback()
        else:
            self.autoRange(padding=0.04)
            self.setXRange(*(self._spectrum_x_limits or EMPTY_X), padding=0)


class VibrationalPlotWidget(pg.PlotWidget):
    secondaryClick = Signal(object)

    def wheelEvent(self, event) -> None:
        # QGraphicsSceneWheelEvent drops the second axis and precise pixel deltas.
        pixels, angles = event.pixelDelta(), event.angleDelta()
        pos = self.mapToScene(event.position().toPoint())
        if not pixels.isNull():
            self.getViewBox().navigate_x(pos, dx=pixels.x(), dy=pixels.y())
        elif abs(angles.x()) > abs(angles.y()):
            self.getViewBox().navigate_x(pos, dx=angles.x() / 3)
        elif angles.y():
            self.getViewBox().navigate_x(pos, factor=.9 if angles.y() > 0 else 1.1)
        # ScrollBegin and ScrollEnd may carry no motion.
        event.accept()

    def viewportEvent(self, event) -> bool:
        if event.type() == QEvent.Type.NativeGesture:
            gesture = event.gestureType()
            kind = Qt.NativeGestureType
            if gesture == kind.ZoomNativeGesture:
                if event.value() > -1:
                    pos = self.mapToScene(event.position().toPoint())
                    self.getViewBox().navigate_x(pos, factor=1 / (1 + event.value()))
            elif gesture == kind.SmartZoomNativeGesture:
                self.getViewBox().fit_spectrum()
            elif gesture not in (kind.BeginNativeGesture, kind.EndNativeGesture):
                return super().viewportEvent(event)
            event.accept()
            return True
        return super().viewportEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            self.secondaryClick.emit(event.position().toPoint())
            event.accept()
            return
        super().mouseReleaseEvent(event)


def register_structural_plot_items(plot: pg.PlotWidget) -> None:
    plot_item = plot.plotItem
    view_box = plot_item.vb
    tag_canvas_item(
        plot_item,
        layer=CanvasLayer.BACKGROUND,
        object_id="plot-container",
        exportable=False,
    )
    tag_canvas_item(
        view_box,
        layer=CanvasLayer.BACKGROUND,
        object_id="view-box",
        exportable=False,
    )
    tag_canvas_item(
        view_box.childGroup,
        layer=CanvasLayer.BACKGROUND,
        object_id="view-box-children",
        exportable=False,
    )
    for axis_name in ("bottom", "left", "top", "right"):
        axis = plot.getAxis(axis_name)
        tag_canvas_item(
            axis,
            layer=CanvasLayer.AXES,
            object_id=f"axis-{axis_name}",
        )
        tag_canvas_item(
            axis.label,
            layer=CanvasLayer.AXES,
            object_id=f"axis-{axis_name}-label",
        )
    tag_canvas_item(
        plot_item.titleLabel,
        layer=CanvasLayer.AXES,
        object_id="plot-title",
    )

def create_vibrational_plot_widget() -> pg.PlotWidget:
    plot = VibrationalPlotWidget(
        viewBox=VibrationalViewBox(),
        axisItems={name: SpectralAxisItem(orientation=name) for name in ("bottom", "top")},
    )
    plot.setBackground("w")
    plot.showGrid(x=False, y=False)
    plot.setMenuEnabled(False)
    plot.setTitle("Raman Phase Finder: spectrum and candidate markers", color="#111111", size="13pt")
    for axis_name in ("bottom", "left"):
        axis = plot.getAxis(axis_name)
        axis.setPen(pg.mkPen("#111111", width=1.2))
        axis.setTextPen(pg.mkPen("#111111"))
        axis_font = QFont()
        axis_font.setPointSize(10)
        axis.setTickFont(axis_font)
        axis.setStyle(tickTextOffset=8)
    plot.setLabel("bottom", "Wavenumber", units="cm-1", color="#111111", **{"font-size": "12pt"})
    plot.setLabel("left", "Intensity", units="a.u.", color="#111111", **{"font-size": "12pt"})
    for name in ("bottom", "top", "left", "right"):
        axis = plot.getAxis(name)
        axis.setSIPrefixEnableRanges(())
        axis.enableAutoSIPrefix(False)
    register_structural_plot_items(plot)
    plot.getViewBox().apply_spectrum_x_limits(EMPTY_X)
    return plot


class SpectrumPlotCanvas(QWidget):
    """Fit the active plot to the available canvas, never to a data-unit ratio."""

    def __init__(self, plot: QWidget) -> None:
        super().__init__()
        self.plot = plot
        self._shown_plot = plot
        self._aspect: float | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        layout.addWidget(plot, 1)

    def show_preview(self, preview: QWidget) -> None:
        self.layout().insertWidget(0, preview, 1)
        self.plot.hide()
        self._shown_plot = preview
        preview.show()
        self._fit_widget()

    def close_preview(self, preview: QWidget) -> None:
        self.layout().removeWidget(preview)
        preview.hide()
        preview.deleteLater()
        self._shown_plot = self.plot
        self.plot.show()
        self._fit_widget()

    def set_aspect(self, aspect: float | None) -> None:
        if self._aspect == aspect:
            return
        self._aspect = aspect
        self._fit_widget()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_widget()

    def _fit_widget(self) -> None:
        widget = self._shown_plot
        if self._aspect is None:
            widget.setMinimumSize(0, 0)
            widget.setMaximumSize(16777215, 16777215)
            self.layout().setAlignment(widget, Qt.AlignmentFlag(0))
            return
        width, height = max(1, self.width()), max(1, self.height())
        target_width = min(width, max(1, round(height * self._aspect)))
        target_height = min(height, max(1, round(target_width / self._aspect)))
        self.layout().setAlignment(widget, Qt.AlignmentFlag.AlignCenter)
        widget.setFixedSize(target_width, target_height)


_BAND_ANNOTATION_LAYERS = {CanvasLayer.MODE_LABELS, CanvasLayer.ASSIGNMENT_LABELS}


def layout_band_annotations(plot) -> None:
    """Pack labels in screen space while their scientific x/y anchors stay fixed."""
    view = plot.getViewBox()
    bounds = view.sceneBoundingRect().adjusted(2, 2, -2, -2)
    if bounds.isEmpty():
        return
    occupied = []
    labels = []
    priorities = {CanvasLayer.PEAK_LABELS: 0, CanvasLayer.MODE_LABELS: 1, CanvasLayer.ASSIGNMENT_LABELS: 2}
    for item in plot.plotItem.items:
        tag = canvas_item_tag(item)
        if tag is None:
            continue
        if tag.layer == CanvasLayer.LEGEND and item.isVisible():
            item.updateTransform()
            occupied.append(item.sceneBoundingRect())
        elif hasattr(item, "_band_annotation_anchor"):
            labels.append((priorities[tag.layer], not tag.exportable, item))
    for _, _, item in sorted(labels, key=lambda entry: (*entry[:2], entry[2].pos().x())):
        point = view.mapViewToScene(item.pos())
        anchor = item._band_annotation_anchor
        width, height = item.textItem.boundingRect().size().toTuple()
        placed = False
        if bounds.left() <= point.x() <= bounds.right() and bounds.top() <= point.y() <= bounds.bottom():
            for row in range(4):
                candidate = anchor + row * (1 if anchor > 0 else -1)
                box = QRectF(point.x() - width / 2, point.y() - candidate * height, width, height)
                if bounds.contains(box) and not any(previous.intersects(box) for previous in occupied):
                    item.setAnchor((.5, candidate))
                    occupied.append(box.adjusted(-2, -1, 2, 1))
                    placed = True
                    break
        if item.isVisible() != placed:
            item.setVisible(placed)


def show_subtraction_layers(
    plot, spectrum: ObservedSpectrum, phases: Mapping[str, tuple[str, str]], bands: Sequence[FittedBand],
    settings: Mapping, *, offset: float, normalization: tuple[float, float], exportable: bool,
    background: tuple[Sequence[float], Sequence[float]] | None = None,
    experiment: tuple[np.ndarray, np.ndarray] | None = None,
    residual_visible: bool = True,
) -> dict[str, tuple[LegendSample, ...]]:
    content = build_subtraction_plot(
        spectrum, phases, bands, settings, offset=offset, normalization=normalization, exportable=exportable,
        background=background, experiment=experiment, residual_visible=residual_visible,
    )
    render_plot_items(plot, content.items)
    return dict(content.legend_samples)


def show_subtraction_experiment(plot, spectrum, fit, normalization, *, experiment_visible, residual_visible):
    prefix = "preview" if fit is not None else "observed"
    residual = next((item for item in plot.listDataItems() if (tag := canvas_item_tag(item)) is not None
                     and tag.object_id == f"{prefix}-{spectrum.id}"), None)
    if residual is not None:
        pen = pg.mkPen(residual.opts["pen"])
        pen.setStyle(Qt.PenStyle.DashLine)
        residual.setPen(pen)
        residual.setVisible(residual_visible)
        tag_canvas_item(residual, layer=CanvasLayer.PROCESSED if fit is not None else CanvasLayer.OBSERVED,
                        owner_id=spectrum.id, object_id=f"subtraction-residual-{spectrum.id}")
    if fit is not None and experiment_visible:
        render_plot_items(plot, (build_subtraction_experiment(spectrum, fit, normalization),))


def show_observed_spectrum(
    plot: pg.PlotWidget,
    spectrum: ObservedSpectrum | None,
    *,
    preview: bool = False,
    background_y: list[float] | None = None,
    bands: list[SpectralBand] | None = None,
    selected_band_index: int | None = None,
    show_band_labels: bool = True,
    show_mode_labels: bool = False,
    show_assignment_labels: bool = False,
    on_band_selected=None,
    preserve_view: bool = False,
    preserve_x_range: bool = False,
    defer_empty_range: bool = False,
    overlays: tuple[tuple[ObservedSpectrum, float], ...] = (),
    overlay_bands: Mapping[str, Sequence[SpectralBand]] | None = None,
    all_observed_black: bool = False,
    plot_node=None,
) -> None:
    """Replace the plotted trace without changing the source spectrum."""
    old_range = plot.viewRange() if preserve_view or preserve_x_range else None
    model = build_observed_plot(
        spectrum, preview=preview, background_y=background_y, bands=bands, selected_band_index=selected_band_index,
        show_band_labels=show_band_labels, show_mode_labels=show_mode_labels, show_assignment_labels=show_assignment_labels,
        overlays=overlays, overlay_bands=overlay_bands, all_observed_black=all_observed_black,
        plot_node=plot_node,
    )
    view = plot.getViewBox()
    if isinstance(view, VibrationalViewBox) and model is not None:
        view.apply_spectrum_x_limits(model.x_limits)
    plot.clear()
    plot._vibrational_is_preview = preview
    if model is None:
        plot._vibrational_spectrum_id = None
        if not defer_empty_range and isinstance(view, VibrationalViewBox):
            view.apply_spectrum_x_limits(EMPTY_X)
            view.setXRange(*EMPTY_X, padding=0)
        return
    plot._vibrational_spectrum_id = model.spectrum_id
    render_plot_items(plot, model.content.items, on_band_selected=on_band_selected)
    plot.setTitle(model.title, color="#111111", size="13pt")
    plot.setLabel("bottom", model.x_axis.text, units=model.x_axis.units)
    plot.setLabel("left", model.y_axis.text, units=model.y_axis.units)
    if preserve_view and old_range is not None:
        plot.setRange(xRange=old_range[0], yRange=old_range[1], padding=0)
    else:
        plot.autoRange(padding=0.04)
        if old_range is not None and spectrum.x:
            left, right = old_range[0]
            if max(left, min(spectrum.x)) < min(right, max(spectrum.x)):
                plot.setXRange(left, right, padding=0)


def show_reference_layers(
    plot: pg.PlotWidget,
    results: list[VibrationalMatchResult],
    visible_keys: set[str],
    colors: dict[str, str],
    *,
    residual_bands: list[SpectralBand] | None = None,
    observed: ObservedSpectrum | None = None,
    preview_key: str | None = None,
    preserve_view: bool = True,
    show_profiles: bool = True,
    show_preview_profile: bool = False,
    show_bands: bool = True,
    show_peak_markers: bool = False,
    show_reference_ticks: bool = False,
    show_mode_labels: bool = False,
    show_assignment_labels: bool = False,
    display_offset: float = 0.0,
    clear_existing: bool = True,
    fit_markers: bool = False,
    observed_bands: Sequence[SpectralBand] = (),
    relative_reference_profiles: bool = False,
) -> dict[str, tuple[LegendSample, ...]]:
    old_range = plot.viewRange() if preserve_view else None
    removable_layers = {
        CanvasLayer.REFERENCE_PROFILE, CanvasLayer.REFERENCE_BANDS, CanvasLayer.REFERENCE_TICKS,
        CanvasLayer.ASSIGNED_BANDS, CanvasLayer.UNASSIGNED_BANDS,
    }
    if clear_existing:
        for item in list(plot.plotItem.items):
            tag = getattr(item, "_vibrational_export_tag", None)
            if tag is not None and (
                tag.layer in removable_layers
                or (tag.layer in _BAND_ANNOTATION_LAYERS and (tag.object_id or "").startswith("reference-band-label-"))
            ):
                plot.removeItem(item)
    standalone = observed is None and getattr(plot, "_vibrational_spectrum_id", None) is None
    content = build_reference_plot(
        results, visible_keys, colors, residual_bands=residual_bands, observed=observed, preview_key=preview_key,
        preserve_view=preserve_view and not standalone, show_profiles=show_profiles, show_preview_profile=show_preview_profile,
        show_bands=show_bands, show_peak_markers=show_peak_markers, show_reference_ticks=show_reference_ticks,
        show_mode_labels=show_mode_labels, show_assignment_labels=show_assignment_labels, display_offset=display_offset,
        fit_markers=fit_markers or standalone, observed_bands=observed_bands, relative_reference_profiles=relative_reference_profiles,
        residual_owner=str(getattr(plot, "_vibrational_spectrum_id", None) or "residual"),
    )
    view = plot.getViewBox()
    standalone_view = standalone and isinstance(view, VibrationalViewBox)
    if standalone_view:
        # Use the actual plotted positions, including any alignment shifts.
        limits = spectrum_x_limits([np.atleast_1d(item.x) for item in content.items])
        if view.apply_spectrum_x_limits(limits) or limits is None:
            old_range = None
    render_plot_items(plot, content.items)
    if old_range is not None:
        plot.setRange(xRange=old_range[0], yRange=old_range[1], padding=0)
    else:
        if visible_keys:
            plot.autoRange(padding=0.04)
        if standalone_view:
            view.setXRange(*(limits or EMPTY_X), padding=0)
    return dict(content.legend_samples)
