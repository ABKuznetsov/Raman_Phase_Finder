from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QEvent, QPointF, Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QLayout, QVBoxLayout, QWidget

from vibrational_finder.band_plot import (
    BAND_LINE, PlotBandDrag, band_plot_menu, layout_labels, measured_band_hit,
)
from vibrational_finder.core.models import SignalKind
from vibrational_finder.core.phase_fit import FittedBand
from vibrational_finder.interface_model.plot_navigation import (
    EMPTY_X, PanGesture, PlotNavigation, ZoomGesture, full_view, full_x_range, merge_limits, pointer_fraction,
)
from vibrational_finder.interface_model.reference_browsing import REFERENCE_PREVIEW_COLOR, reference_preview_y
from vibrational_finder.models import ObservedSpectrum, SpectralBand, VibrationalMatchResult
from vibrational_finder.plugin_api.frontend import MOVE_PLOT_BAND
from vibrational_finder.plugin_api.plot_bands import BandPlotView
from vibrational_finder.plot_export.metadata import canvas_item_tag, tag_canvas_item
from vibrational_finder.plot_model import CanvasItemTag, CanvasLayer, LegendSample, PlotCurve, PlotPen
from vibrational_finder.plot_observed import build_observed_plot
from vibrational_finder.plot_references import build_reference_plot
from vibrational_finder.plot_subtraction import build_subtraction_experiment, build_subtraction_plot
from vibrational_finder.ui.plot_model_renderer import render_plot_items
from vibrational_finder.units import spectral_x_to_nm
from vibrational_finder.plot_settings import wavelength_tick_labels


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
        return wavelength_tick_labels(values, spacing, self.wavelength_context)


class VibrationalViewBox(pg.ViewBox):
    def __init__(self) -> None:
        super().__init__(enableMenu=False)
        self.setMouseMode(pg.ViewBox.PanMode)
        self.setMouseEnabled(x=True, y=True)
        self.full_range_callback = None
        self._spectrum_x_limits = None
        self._navigation = PlotNavigation()
        self._gesture = None
        self.pan_on_press = False

    def _cancel_navigation(self):
        if isinstance(self._gesture, ZoomGesture):
            self.rbScaleBox.hide()
        self._gesture = None

    @property
    def navigation_range(self):
        return self._navigation.full

    def apply_spectrum_x_limits(self, limits: tuple[float, float] | None) -> bool:
        limits = limits or EMPTY_X
        if self._spectrum_x_limits == limits:
            return False
        self._spectrum_x_limits = limits
        self._cancel_navigation()
        self.setLimits(xMin=limits[0], xMax=limits[1], minXRange=(limits[1] - limits[0]) * 1e-8)
        return True

    def update_navigation(self, y_extent, *, previous=None, x_only=False):
        navigation = PlotNavigation(full_view(self._spectrum_x_limits, y_extent))
        if self._navigation != navigation or previous is None:
            self._cancel_navigation()
            self._navigation = navigation
        view = navigation.full if previous is None else navigation.retain(previous, x_only=x_only)
        self._set_navigation_view(view)

    def _canvas_view(self):
        x, y = self.viewRange()
        return tuple(x), tuple(y)

    def _set_navigation_view(self, view):
        if view != self._canvas_view() or any(self.autoRangeEnabled()):
            self.setRange(xRange=view[0], yRange=view[1], padding=0)

    def _scene_bounds(self):
        rect = self.mapRectToScene(self.rect())
        return rect.left(), rect.top(), rect.right(), rect.bottom()

    def navigate_wheel(self, scene_position, *, pixels=(0., 0.), angles=(0., 0.)):
        if pixels == (0., 0.) and angles == (0., 0.):
            return
        box = self._scene_bounds()
        anchor = pointer_fraction((scene_position.x(), scene_position.y()), box)
        if anchor is not None:
            self._set_navigation_view(self._navigation.wheel(
                self._canvas_view(), anchor, box[2] - box[0], pixels=pixels, angles=angles,
            ))

    def navigate_pinch(self, scene_position, factor):
        anchor = pointer_fraction((scene_position.x(), scene_position.y()), self._scene_bounds())
        if anchor is not None:
            self._set_navigation_view(self._navigation.zoom(self._canvas_view(), anchor, factor))

    def wheelEvent(self, event, axis=None) -> None:
        delta = event.delta()
        angles = (delta, 0.) if event.orientation() == Qt.Orientation.Horizontal else (0., delta)
        self.navigate_wheel(event.scenePos(), angles=angles)
        event.accept()

    def mouseDragEvent(self, event, axis=None) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            event.ignore()
            return
        band_handler = getattr(self, "on_band_drag", None)
        if axis is None and band_handler is not None and band_handler(event):
            event.accept()
            return
        if event.isStart():
            self._cancel_navigation()
            point = event.buttonDownScenePos()
            origin = point.x(), point.y()
            left, top, right, bottom = box = self._scene_bounds()
            if pointer_fraction(origin, box) is not None:
                if axis is not None or self.pan_on_press:
                    self._gesture = PanGesture(self._canvas_view(), origin, (right-left, bottom-top))
                else:
                    self._gesture = ZoomGesture(self._canvas_view(), origin, box)
        event.accept()
        gesture = self._gesture
        if gesture is None:
            return
        position = event.scenePos().toTuple()
        if isinstance(gesture, ZoomGesture) and not event.isFinish():
            rect = gesture.rectangle(position)
            if rect is None:
                self.rbScaleBox.hide()
            else:
                x0, y0, x1, y1 = rect
                self.rbScaleBox.setPen(pg.mkPen("#2168bc", width=1.5))
                self.rbScaleBox.setBrush(pg.mkBrush(33, 104, 188, 42))
                self.updateScaleBox(self.mapFromScene(QPointF(x0, y0)), self.mapFromScene(QPointF(x1, y1)))
            return
        if event.isFinish():
            self._cancel_navigation()
        self._set_navigation_view(gesture.range_at(position, self._navigation.full))

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            event.ignore()
            return
        self.fit_spectrum()
        event.accept()

    def fit_spectrum(self) -> None:
        self._cancel_navigation()
        if self.full_range_callback is not None:
            self.full_range_callback()
        else:
            self._set_navigation_view(self._navigation.full)


class VibrationalPlotWidget(pg.PlotWidget):
    secondaryClick = Signal(object)
    band_plot = BandPlotView()
    on_band_edit = None
    _band_drag = None
    _band_drag_line = None

    def _band_point(self, point):
        view = self.getViewBox()
        if not view.sceneBoundingRect().contains(point):
            return None
        hits = []
        for item in self.plotItem.items:
            if not item.isVisible():
                continue
            tag = canvas_item_tag(item)
            if tag is not None and tag.layer == CanvasLayer.LEGEND and item.sceneBoundingRect().contains(point):
                return None
            target = getattr(item, "_band_target", None)
            if target is not None:
                x, y = item.getData()
                position = view.mapViewToScene(QPointF(float(x[0]), float(y[0])))
                hits.append((target, position.x(), position.y(), item.opts["size"]))
        target = measured_band_hit(hits, point.x(), point.y())
        return view.mapSceneToView(point).x(), target

    def select_band_at(self, event) -> None:
        callback = getattr(self, "_on_plot_band_selected", None)
        if callback is None or event.button() != Qt.MouseButton.LeftButton:
            return
        location = self._band_point(event.scenePos())
        target = location[1] if location else None
        if target is not None:
            event.accept()
            callback(target)

    def band_menu_at(self, point):
        scene = self.viewportTransform().inverted()[0].map(QPointF(point))
        location = self._band_point(scene)
        if location is not None:
            x, target = location
            return band_plot_menu(self.band_plot, target, x)
        return None

    def set_band_plot(self, model) -> None:
        self._clear_band_drag()
        self.band_plot = model if model is not None else BandPlotView()

    def _clear_band_drag(self):
        self._band_drag = None
        if self._band_drag_line is not None:
            self.removeItem(self._band_drag_line)
            self._band_drag_line = None

    def drag_plot_band(self, event) -> bool:
        view = self.getViewBox()
        if event.isStart():
            location = self._band_point(event.buttonDownScenePos()) if self.on_band_edit is not None else None
            if location is None or location[1] is None:
                return False
            x, target = location
            marker = next((item for item in self.band_plot.markers if item.target == target), None)
            if marker is None:
                return False
            self._band_drag = PlotBandDrag(marker, x, tuple(view.viewRange()[0])), self.band_plot
        if self._band_drag is None:
            return False
        drag, expected = self._band_drag
        destination = drag.position(view.mapSceneToView(event.scenePos()).x())
        if event.isFinish():
            self._clear_band_drag()
            if destination != drag.marker.x:
                self.on_band_edit(MOVE_PLOT_BAND, drag.marker.target, {"position": destination}, expected)
        else:
            if self._band_drag_line is None:
                line = pg.InfiniteLine(angle=90, pen=pg.mkPen(BAND_LINE, style=Qt.PenStyle.DashLine))
                tag_canvas_item(line, layer=CanvasLayer.CURSOR, object_id="band-drag-position", exportable=False)
                self.addItem(line, ignoreBounds=True)
                self._band_drag_line = line
            self._band_drag_line.setValue(destination)
        return True

    def refresh_navigation(self, *, previous=None, x_only=False):
        """Gather data bounds once per plot update, outside the gesture path."""
        view = self.getViewBox()
        measure_x = getattr(self, "_vibrational_spectrum_id", None) is None
        horizontal, vertical, hidden_vertical = [], [], []
        for item in self.plotItem.items:
            bounds = getattr(item, "dataBounds", None)
            tag = canvas_item_tag(item)
            if bounds is None or tag is not None and tag.layer in {CanvasLayer.CURSOR, CanvasLayer.GRID, CanvasLayer.LEGEND}:
                continue
            if item.isVisible():
                if measure_x:
                    horizontal.append(bounds(0))
                # A catalog guide spans the current view. It has no measured Y range.
                if measure_x or tag is None or tag.object_id != "catalog-preview-bands":
                    vertical.append(bounds(1))
            elif tag is not None and tag.layer in {CanvasLayer.OBSERVED, CanvasLayer.PROCESSED}:
                hidden_vertical.append(bounds(1))
        if measure_x:
            limits = merge_limits(horizontal)
            view.apply_spectrum_x_limits(full_x_range(*limits) if limits is not None else None)
        view.update_navigation(merge_limits(vertical) or merge_limits(hidden_vertical),
                               previous=previous, x_only=x_only)

    def _scene_position(self, event):
        return self.viewportTransform().inverted()[0].map(event.position())

    def wheelEvent(self, event) -> None:
        # QGraphicsSceneWheelEvent drops the second axis and precise pixel deltas.
        pixels, angles = event.pixelDelta(), event.angleDelta()
        self.getViewBox().navigate_wheel(self._scene_position(event),
                                        pixels=(pixels.x(), pixels.y()), angles=(angles.x(), angles.y()))
        event.accept()

    def event(self, event) -> bool:
        # On macOS gestures may arrive on the scroll area instead of the viewport.
        if event.type() == QEvent.Type.NativeGesture and self._native_gesture(event):
            return True
        return super().event(event)

    def viewportEvent(self, event) -> bool:
        if event.type() == QEvent.Type.NativeGesture and self._native_gesture(event):
            return True
        return super().viewportEvent(event)

    def _native_gesture(self, event) -> bool:
        gesture = event.gestureType()
        kind = Qt.NativeGestureType
        view = self.getViewBox()
        if gesture == kind.ZoomNativeGesture:
            if event.value() > -1:
                view.navigate_pinch(self._scene_position(event), 1 / (1 + event.value()))
        elif gesture == kind.SmartZoomNativeGesture:
            if event.value() > 0:
                view.navigate_pinch(self._scene_position(event), .5)
            else:
                view.fit_spectrum()
        elif gesture not in (kind.BeginNativeGesture, kind.EndNativeGesture):
            return False
        event.accept()
        return True

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.getViewBox().pan_on_press = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        view = self.getViewBox()
        if event.button() == Qt.MouseButton.LeftButton and view.sceneBoundingRect().contains(self._scene_position(event)):
            view.fit_spectrum()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.RightButton:
            self.secondaryClick.emit(event.position().toPoint())
            event.accept()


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
    plot.scene().sigMouseClicked.connect(plot.select_band_at)
    plot.getViewBox().on_band_drag = plot.drag_plot_band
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
    plot.refresh_navigation()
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


def layout_band_annotations(plot) -> None:
    """Pack labels in screen space while their scientific x/y anchors stay fixed."""
    view = plot.getViewBox()
    rect = view.sceneBoundingRect().adjusted(2, 2, -2, -2)
    if rect.isEmpty():
        return
    bounds = rect.left(), rect.top(), rect.right(), rect.bottom()
    occupied = []
    labels = []
    for item in plot.plotItem.items:
        tag = canvas_item_tag(item)
        if tag is None:
            continue
        if tag.layer == CanvasLayer.LEGEND and item.isVisible():
            item.updateTransform()
            box = item.sceneBoundingRect()
            occupied.append((box.left(), box.top(), box.right(), box.bottom()))
        elif (label := getattr(item, "_band_annotation", None)) is not None:
            point = view.mapViewToScene(item.pos())
            labels.append((item, label, point.x(), point.y()))
    if not labels:
        return
    from vibrational_finder.plot_settings import finder_plot_defaults
    settings = getattr(plot, "label_settings", None) or finder_plot_defaults()

    def measure(item, text):
        if item.toPlainText() != text:
            item.setText(text)
        return item.textItem.boundingRect().size().toTuple()

    visible = set()
    for item, key, text, details, (a, b, c, d), (x, y) in layout_labels(labels, settings, bounds, occupied, measure):
        visible.add(item)
        item.setToolTip(details)
        item.label_key, item.settings = key, settings
        item.commit = getattr(plot, "on_label_edit", None) if canvas_item_tag(item).exportable else None
        item.offset = ((a+c-2*x)/(2*(d-b)), (b+d-2*y)/(2*(d-b)))
        item.setAnchor(((x-a)/(c-a), (y-b)/(d-b)))
    for item, *_ in labels:
        if item.isVisible() != (item in visible):
            item.setVisible(item in visible)


def show_subtraction_layers(
    plot, spectrum: ObservedSpectrum, phases: Mapping[str, tuple[str, str]], bands: Sequence[FittedBand],
    settings: Mapping, *, offset: float, normalization: tuple[float, float], exportable: bool,
    background: tuple[Sequence[float], Sequence[float]] | None = None,
    experiment: tuple[np.ndarray, np.ndarray] | None = None,
    residual_visible: bool = True,
    hidden_phases: frozenset[str] = frozenset(),
) -> dict[str, tuple[LegendSample, ...]]:
    content = build_subtraction_plot(
        spectrum, phases, bands, settings, offset=offset, normalization=normalization, exportable=exportable,
        background=background, experiment=experiment, residual_visible=residual_visible, hidden_phases=hidden_phases,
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
    band_plot: BandPlotView | None = None,
    on_band_selected=None,
    preserve_view: bool = False,
    preserve_x_range: bool = False,
    defer_navigation: bool = False,
    overlays: tuple[tuple[ObservedSpectrum, float], ...] = (),
    all_observed_black: bool = False,
) -> None:
    """Replace the plotted trace without changing the source spectrum."""
    old_range = plot.viewRange() if (preserve_view or preserve_x_range) and not defer_navigation else None
    plot._on_plot_band_selected = on_band_selected
    plot.set_band_plot(band_plot)
    model = build_observed_plot(
        spectrum, preview=preview, background_y=background_y, band_plot=band_plot,
        overlays=overlays, all_observed_black=all_observed_black,
    )
    view = plot.getViewBox()
    if isinstance(view, VibrationalViewBox) and model is not None:
        view.apply_spectrum_x_limits(model.x_limits)
    plot.clear()
    plot._vibrational_is_preview = preview
    if model is None:
        plot._vibrational_spectrum_id = None
        if not defer_navigation:
            plot.refresh_navigation()
        return
    plot._vibrational_spectrum_id = model.spectrum_id
    render_plot_items(plot, model.content.items)
    plot.setTitle(model.title, color="#111111", size="13pt")
    plot.setLabel("bottom", model.x_axis.text, units=model.x_axis.units)
    plot.setLabel("left", model.y_axis.text, units=model.y_axis.units)
    if not defer_navigation:
        plot.refresh_navigation(previous=old_range, x_only=preserve_x_range and not preserve_view)


def show_catalog_preview(plot, preview, observed, *, show_profiles=True, show_bands=True):
    observed_y = observed.y if observed is not None else ()
    curves = []
    for index, (x, relative_y) in enumerate(preview.profiles if show_profiles else ()):
        curves.append(PlotCurve(
            np.asarray(x), np.asarray(reference_preview_y(relative_y, observed_y)),
            CanvasItemTag(CanvasLayer.REFERENCE_PROFILE, object_id=f"catalog-preview-profile-{index}"),
            PlotPen(REFERENCE_PREVIEW_COLOR, 1.5),
        ))
    if show_bands and preview.positions:
        extent = (min(observed_y), max(observed_y)) if len(observed_y) else None
        low, high = full_view(None, extent)[1]
        curves.append(PlotCurve(
            np.repeat(preview.positions, 2), np.tile((low, high), len(preview.positions)),
            CanvasItemTag(CanvasLayer.REFERENCE_BANDS, object_id="catalog-preview-bands"),
            PlotPen(REFERENCE_PREVIEW_COLOR, 1.0), connect="pairs", ignore_bounds=observed is not None,
        ))
    render_plot_items(plot, curves)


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
    show_positions: bool = False,
    show_mode_labels: bool = False,
    show_assignment_labels: bool = False,
    display_offset: float = 0.0,
    clear_existing: bool = True,
    fit_markers: bool = False,
    observed_bands: Sequence[SpectralBand] = (),
    relative_reference_profiles: bool = False,
) -> dict[str, tuple[LegendSample, ...]]:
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
        show_positions=show_positions, show_mode_labels=show_mode_labels, show_assignment_labels=show_assignment_labels, display_offset=display_offset,
        fit_markers=fit_markers or standalone, observed_bands=observed_bands, relative_reference_profiles=relative_reference_profiles,
        residual_owner=str(getattr(plot, "_vibrational_spectrum_id", None) or "residual"),
    )
    render_plot_items(plot, content.items)
    return dict(content.legend_samples)
