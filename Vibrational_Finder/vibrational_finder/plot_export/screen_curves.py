"""Adapt Qt spectrum items without changing data, hit testing or auto-range."""

from bisect import bisect_left, bisect_right
from math import isclose
from weakref import WeakSet

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QObject, QRectF, Qt, QTimer
from PySide6.QtGui import QImage, QPainter, QTransform
from PySide6.QtWidgets import QLabel, QStatusBar
from shiboken6 import isValid

from vibrational_finder.core.plot_runtime import (
    CurveRefinement, FrameLoop, MotionWindow, ScreenSeries, frame_rate_text, sample_range,
)


def register_curve(item):
    if not isinstance(item, pg.PlotDataItem) or item.xData is None or len(item.xData) < 3:
        return
    view = item.getViewBox()
    if view is None:
        return
    if not hasattr(view, "_raman_display"):
        view._raman_display = _Display(view)
    view._raman_display.add(item)


def _cover_jump(item, lo, hi, pixels):
    """Qt can paint a changed transform before the next paced data update."""
    screen = item._raman_screen
    if item._raman_series is None or not screen.isVisible() or screen.xData is None:
        return
    x = item.xData
    if (len(screen.xData) and screen.xData[0] <= max(x[0], lo)
            and screen.xData[-1] >= min(x[-1], hi)):
        return
    # One bounded overview per trace prevents holes on abrupt zoom-outs and
    # long jumps. The next SDK frame selects the detailed local window.
    if item._raman_overview is None:
        if len(x) <= 4 * pixels:
            item._raman_overview = x, item.yData
        else:
            curve = item._raman_series.visible(x[0], x[-1], pixels)
            indices = np.asarray(curve.indices, dtype=np.intp)
            item._raman_overview = x[indices], item.yData[indices]
    item._raman_window = None
    screen.setData(*item._raman_overview, pen=item.opts["pen"])


class _ScreenCurve(pg.PlotCurveItem):
    """Keep a native-resolution stroke while only the viewport origin moves."""

    _tile = None
    _scale = None

    def setData(self, *args, **kwargs):
        self._tile = None
        super().setData(*args, **kwargs)

    def paint(self, painter, option, widget):
        view = self.getViewBox()
        tr = painter.worldTransform()
        ratio = painter.device().devicePixelRatioF()
        scale = tr.m11(), tr.m22(), ratio
        old, self._scale = self._scale, scale
        if (old is None or not all(isclose(a, b) for a, b in zip(scale, old))
                or tr.isRotating() or view is None or self.xData is None or len(self.xData) < 512):
            self._tile = None
            return super().paint(painter, option, widget)

        # Work entirely in physical pixels. Never stretch a previous zoom level.
        area = tr.mapRect(view.viewRect())
        rect = QRectF(area.x() * ratio, area.y() * ratio,
                      area.width() * ratio, area.height() * ratio).toAlignedRect()
        tx, ty = tr.dx() * ratio, tr.dy() * ratio
        if self._tile is not None:
            image, origin_x, origin_y = self._tile
            left, top = round(tx - origin_x), round(ty - origin_y)
            if not image.rect().translated(left, top).contains(rect):
                self._tile = None
        if self._tile is None:
            padx, pady = rect.width() // 3, rect.height() // 5
            bounds = rect.adjusted(-padx, -pady, padx, pady)
            # Share a 16 MiB upper bound between the visible plot's traces.
            count = len(view._raman_display.items)
            if rect.isEmpty() or bounds.width() * bounds.height() * max(1, count) > 4_194_304:
                return super().paint(painter, option, widget)
            left, top = bounds.x(), bounds.y()
            image = QImage(bounds.size(), QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(Qt.GlobalColor.transparent)
            with QPainter(image) as layer:
                layer.setWorldTransform(QTransform(scale[0] * ratio, 0., 0., scale[1] * ratio,
                                                   tx - left, ty - top))
                super().paint(layer, option, widget)
            self._tile = image, tx - left, ty - top
        painter.save()
        try:
            painter.resetTransform()
            painter.scale(1 / ratio, 1 / ratio)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
            painter.drawImage(left, top, image)
        finally:
            painter.restore()


class _Display(QObject):
    """One Core presenter per ViewBox. Plot.clear() can discard old items."""

    def __init__(self, view):
        super().__init__(view)
        self.items = WeakSet()
        self.exporting = False
        self._rate_label = None
        self.frames = FrameLoop(self.draw, self.schedule, self.cancel, refresh_rate=self.refresh_rate,
                                on_rates=self.report_rates)
        self.refining = QTimer(self)
        self.refining.timeout.connect(self._refine)
        view.sigRangeChanged.connect(self._navigate)
        view.sigResized.connect(self.request)
        view.destroyed.connect(self.frames.close)

    def refresh_rate(self):
        widget = self.parent().getViewWidget()
        screen = widget.screen() if widget is not None else None
        return screen.refreshRate() if screen is not None else None

    def report_rates(self, rates):
        if self._rate_label is None or not isValid(self._rate_label):
            widget = self.parent().getViewWidget()
            if rates is None or widget is None or not widget.isVisible():
                return
            status = widget.window().findChild(QStatusBar)
            if status is None:
                return
            self._rate_label = QLabel(status)
            status.addPermanentWidget(self._rate_label)
            self.destroyed.connect(self._rate_label.deleteLater)
        self._rate_label.setText(frame_rate_text(rates))
        self._rate_label.setVisible(rates is not None)

    def schedule(self, delay, callback):
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setTimerType(Qt.TimerType.PreciseTimer)
        timer.timeout.connect(callback)
        timer.timeout.connect(timer.deleteLater)
        timer.start(delay)
        return timer

    @staticmethod
    def cancel(timer):
        timer.stop()
        timer.deleteLater()

    def add(self, item):
        if item in self.items:
            return
        self.items.add(item)
        item._raman_screen = _ScreenCurve()
        item._raman_screen.setParentItem(item)
        item.sigPlotChanged.connect(self.changed)
        self.changed(item)

    def changed(self, item):
        if getattr(item, "_refiner", None) is not None:
            item._refiner.close()
        item._refiner = None
        item._raman_screen.hide()
        item.curve.setOpacity(1.)
        item._raman_series = None
        item._raman_window = None
        item._raman_overview = None
        x, y = item.xData, item.yData
        # Leave markers, paired segments, gaps and custom plugin curves alone.
        if (x is None or y is None or len(x) < 3 or len(x) != len(y)
                or item.opts["symbol"] is not None or item.opts["fillLevel"] is not None
                or not isinstance(item.opts["connect"], str) or item.opts["connect"] == "pairs"
                or not np.isfinite(x).all() or not np.isfinite(y).all() or not (x[1:] > x[:-1]).all()):
            return
        item._raman_series = ScreenSeries(x, y)
        self.request()

    def request(self, *_):
        if not self.exporting and self.items:
            self.frames.request()

    def _navigate(self, *_):
        if self.exporting or not self.items:
            return
        view = self.parent()
        lo, hi = view.viewRange()[0]
        pixels = self._pixels()
        for item in self.items:
            if isValid(item) and item.getViewBox() is view:
                _cover_jump(item, lo, hi, pixels)
        self.request()

    def _pixels(self):
        view = self.parent()
        widget = view.getViewWidget()
        return max(1, round(view.width() * (widget.devicePixelRatioF() if widget else 1.)))

    def _refine(self):
        if self.exporting:
            return
        pending = False
        for item in tuple(self.items):
            if not isValid(item) or item._refiner is None:
                continue
            engine = item._refiner
            if item.getViewBox() is not self.parent():
                engine.close()
                item._refiner = None
                continue
            try:
                result = engine.poll()
                pending |= engine.navigation.busy
                if result is None:
                    continue
                data, final = result
                xy = np.frombuffer(data, dtype=np.float64).reshape(-1, 2)
                item._raman_screen.setData(xy[:, 0], xy[:, 1], pen=item.opts["pen"])
                item._raman_screen.show()
                item.curve.setOpacity(0.)
                if final:
                    view = engine.target
                    item._raman_window = MotionWindow(view.start, view.end, view.width)
            except (ValueError, RuntimeError, MemoryError):
                engine.close()
                item._refiner = None
                item._raman_screen.hide()
                item.curve.setOpacity(1.)
        if not pending:
            self.refining.stop()

    def draw(self):
        view = self.parent()
        if self.exporting or view.width() <= 0:
            return
        pixels = self._pixels()
        lo, hi = view.viewRange()[0]
        for item in self.items:
            if not isValid(item) or item.getViewBox() is not view or item._raman_series is None:
                continue
            screen = item._raman_screen
            window = item._raman_window
            if (window is not None and window.covers(lo, hi, pixels)
                    and screen.opts["pen"] == pg.mkPen(item.opts["pen"])):
                # The ViewBox already applied the latest transform to the same path.
                continue
            times = item._raman_series.series.times
            left, right, width = lo, hi, pixels
            first, stop = bisect_left(times, lo), bisect_right(times, hi)
            pen = item.opts["pen"]
            item._raman_window = None
            if stop - first > pixels:
                window = item._raman_window = MotionWindow.around(lo, hi, pixels)
                left, right, width = window.left, window.right, window.pixels
            if len(times) > 65536 and stop - first > 4 * pixels:
                from scientific_core.plot import PlotViewport
                from vibrational_finder.core.task_runtime import resource_host

                target = PlotViewport(float(left), float(right), width, 1)
                if item._refiner is None:
                    group = self.frames.app.resources(resource_host())
                    item._refiner = CurveRefinement(item._raman_series, group, target)
                item._refiner.request(target)
                if not self.refining.isActive():
                    self.refining.start(12)
                continue
            if item._refiner is not None:
                item._refiner.close()
                item._refiner = None
            indices = sample_range(times, left, right)
            if indices.stop - indices.start > 4 * width:
                curve = item._raman_series.visible(left, right, width)
                indices = np.asarray(curve.indices, dtype=np.intp)
            screen.setData(item.xData[indices], item.yData[indices], pen=pen)
            screen.show()
            # Keep the original curve visible to PlotDataItem.dataBounds().
            item.curve.setOpacity(0.)

    def set_exporting(self, exporting):
        self.exporting = exporting
        for item in self.items:
            if isValid(item) and item._raman_series is not None:
                item._raman_screen.setVisible(not exporting)
                item.curve.setOpacity(1. if exporting else 0.)
        if not exporting:
            self.request()
