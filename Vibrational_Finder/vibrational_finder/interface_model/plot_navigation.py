"""Spectral viewport geometry shared by all plot renderers."""

from collections.abc import Iterable
from dataclasses import dataclass
from math import exp, isfinite, log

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


def zoom_axis(axis: Axis, fraction: float, factor: float, limits: Axis) -> Axis:
    """Keep the point under the cursor still until a boundary is reached."""
    span = axis[1] - axis[0]
    width = max((limits[1] - limits[0]) * 1e-8, span * factor)
    return bounded_axis(axis[0] + (span - width) * fraction, width, limits)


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
        dx = (self.origin[0] - position[0]) / width
        dy = (position[1] - self.origin[1]) / height
        x, y = self.view
        return (
            bounded_axis(x[0] + dx * (x[1] - x[0]), x[1] - x[0], full[0]),
            bounded_axis(y[0] + dy * (y[1] - y[0]), y[1] - y[0], full[1]),
        )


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
        return (zoom_axis(view[0], anchor[0], factor, self.full[0]),
                zoom_axis(view[1], anchor[1], factor, self.full[1]))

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
            x = view[0]
            span = x[1] - x[0]
            return bounded_axis(x[0] - dx * span / width, span, self.full[0]), view[1]
        return self.zoom(view, anchor, exp(-max(-600., min(600., dy)) / 300))
