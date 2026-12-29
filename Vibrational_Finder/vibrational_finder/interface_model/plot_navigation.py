"""Spectral viewport geometry shared by all plot renderers."""

from collections.abc import Iterable
from dataclasses import dataclass
from math import exp, isfinite, log

from vibrational_finder.core.scientific_core_runtime import require_scientific_core

Axis = tuple[float, float]
Point = tuple[float, float]
ViewRange = tuple[Axis, Axis]
Bounds = tuple[float, float, float, float]

EMPTY_X: Axis = (0., 2000.)
EMPTY_Y: Axis = (0., 1.)
EMPTY_VIEW: ViewRange = (EMPTY_X, EMPTY_Y)
_WHEEL_LOG_STEP = log(.84)


def merge_limits(ranges: Iterable[Axis | None]) -> Axis | None:
    low, high = float("inf"), float("-inf")
    for extent in ranges:
        if extent is None:
            continue
        start, end = extent
        if start is not None and end is not None and isfinite(start) and isfinite(end) and start <= end:
            low, high = min(low, start), max(high, end)
    return (low, high) if low <= high else None


def full_x_range(low: float, high: float) -> Axis:
    if not (isfinite(low) and isfinite(high) and low <= high):
        return EMPTY_X
    # A single band needs a nonzero, centred range.
    return (low - 10., high + 10.) if low == high else (low, high)


def full_view(x: Axis | None, y: Axis | None) -> ViewRange:
    if y is None:
        return x or EMPTY_X, EMPTY_Y
    low, high = y
    pad = (high - low) * .04 if high > low else max(abs(low), 1.) * .05
    return x or EMPTY_X, (low - pad, high + pad)


def fit_plot_bounds(
    bounds: tuple[int, int, int, int], aspect: float | None,
) -> tuple[int, int, int, int]:
    """Center a plot in the available pixel bounds (right and bottom exclusive)."""
    left, top, right, bottom = bounds
    width, height = right - left, bottom - top
    if aspect is None or width <= 0 or height <= 0:
        return bounds
    if width > height * aspect:
        fitted = max(1, round(height * aspect))
        left += (width - fitted) // 2
        right = left + fitted
    else:
        fitted = max(1, round(width / aspect))
        top += (height - fitted) // 2
        bottom = top + fitted
    return left, top, right, bottom


def pointer_fraction(position: Point, bounds: Bounds) -> Point | None:
    """Return data-axis fractions for a point in a top-down canvas."""
    x, y = position
    left, top, right, bottom = bounds
    if left <= x < right and top <= y < bottom:
        return (x - left) / (right - left), (bottom - y) / (bottom - top)
    return None


def bounded_axis(left: float, width: float, limits: Axis) -> Axis:
    low, high = limits
    width = max((high - low) * 1e-8, width)
    if width >= high - low:
        return limits
    left = max(low, min(left, high - width))
    return left, min(high, left + width)


def _viewport(view, width=1., height=1.):
    require_scientific_core()
    from scientific_core.plot import PlotViewport

    x, y = view
    return PlotViewport(float(x[0]), float(x[1]), float(width), float(height), y_range=tuple(map(float, y)))


def _bounded(viewport, full):
    bottom, top = viewport.y_range
    return (bounded_axis(viewport.start, viewport.end - viewport.start, full[0]),
            bounded_axis(bottom, top - bottom, full[1]))


@dataclass(frozen=True, slots=True)
class ZoomGesture:
    """Clip the selection to the plot. A thin strip zooms just one axis."""

    view: ViewRange
    origin: Point
    bounds: Bounds

    def rectangle(self, position: Point) -> Bounds | None:
        left, top, right, bottom = self.bounds
        if pointer_fraction(self.origin, self.bounds) is None:
            return None
        x, y = position
        x0, x1 = sorted((self.origin[0], min(right, max(left, x))))
        y0, y1 = sorted((self.origin[1], min(bottom, max(top, y))))
        if max(x1-x0, y1-y0) < 6:
            return None
        if x1-x0 < 6:
            x0, x1 = left, right
        if y1-y0 < 6:
            y0, y1 = top, bottom
        return x0, y0, x1, y1

    def range_at(self, position: Point, full: ViewRange) -> ViewRange:
        selection = self.rectangle(position)
        if selection is None:
            return self.view
        left, top, right, bottom = self.bounds
        x0, y0, x1, y1 = selection
        (xmin, xmax), (ymin, ymax) = self.view
        dx = (xmax-xmin)/(right-left)
        dy = (ymax-ymin)/(bottom-top)
        return (bounded_axis(xmin + (x0-left)*dx, (x1-x0)*dx, full[0]),
                bounded_axis(ymin + (bottom-y1)*dy, (y1-y0)*dy, full[1]))


@dataclass(frozen=True, slots=True)
class PanGesture:
    """The view and pointer captured once at the start of a drag."""

    view: ViewRange
    origin: Point
    size: Point

    def range_at(self, position: Point, full: ViewRange) -> ViewRange:
        width, height = self.size
        if min(width, height) <= 0.:
            return self.view
        frame = _viewport(self.view, width, height)
        return _bounded(frame.pan(self.origin[0] - position[0], self.origin[1] - position[1]), full)


@dataclass(frozen=True, slots=True)
class PlotNavigation:
    """Map pointer gestures to data ranges within the full spectrum."""

    full: ViewRange = EMPTY_VIEW

    def retain(self, view: ViewRange, *, x_only: bool = False) -> ViewRange:
        x, y = view
        x_full = self.full[0]
        new_x = (bounded_axis(x[0], x[1] - x[0], x_full)
                 if max(x[0], x_full[0]) < min(x[1], x_full[1]) else x_full)
        return (new_x,
                self.full[1] if x_only else bounded_axis(y[0], y[1] - y[0], self.full[1]))

    def zoom(self, view: ViewRange, anchor: Point, factor: float) -> ViewRange:
        if factor <= 0 or not isfinite(factor) or factor == 1.:
            return view
        # Core uses magnification and top-down pixels. Raman limits the visible span.
        def magnification(axis, bounds):
            span = axis[1] - axis[0]
            limit = bounds[1] - bounds[0]
            return span / min(limit, max(span * factor, limit * 1e-8))

        try:
            zoomed = _viewport(view).zoom(magnification(view[0], self.full[0]), anchor=float(anchor[0]),
                                          y_factor=magnification(view[1], self.full[1]), y_anchor=1. - anchor[1])
        except ValueError:
            # Extremely close limits can round to the same coordinate.
            return view
        return _bounded(zoomed, self.full)

    def wheel(self, view: ViewRange, anchor: Point, width: float, *,
              pixels: Point = (0., 0.), angles: Point = (0., 0.)) -> ViewRange:
        if pixels == (0., 0.):
            dx, dy = angles
            if abs(dx) <= abs(dy):
                return self.zoom(view, anchor, exp(_WHEEL_LOG_STEP * max(-20., min(20., dy / 120))))
            pixels = dx / 3, 0.
        dx, dy = pixels
        if abs(dx) > abs(dy):
            if width <= 0.:
                return view
            moved = _viewport(view, width).pan(-dx)
            return bounded_axis(moved.start, moved.end - moved.start, self.full[0]), view[1]
        return self.zoom(view, anchor, exp(-max(-600., min(600., dy)) / 300))
