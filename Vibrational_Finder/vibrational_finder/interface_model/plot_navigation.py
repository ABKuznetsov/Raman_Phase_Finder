"""Spectral navigation in data coordinates, independent of the GUI toolkit."""
from math import exp, isfinite

Axis = tuple[float, float]
EMPTY_X: Axis = (0.0, 2000.0)


def full_x_range(low: float, high: float) -> Axis:
    if not (isfinite(low) and isfinite(high)):
        return EMPTY_X
    # A card with one line still needs a nonzero, centred view.
    if low == high:
        return low - 10.0, high + 10.0
    return low, high


def bounded_axis(left: float, width: float, limits: Axis) -> Axis:
    low, high = limits
    if width >= high - low:
        return limits
    left = max(low, min(left, high - width))
    return left, left + width


def zoom_axis(axis: Axis, fraction: float, factor: float, limits: Axis) -> Axis:
    """Keep the point under the cursor still until a boundary is reached."""
    span = axis[1] - axis[0]
    width = max((limits[1] - limits[0]) * 1e-8, span * factor)
    return bounded_axis(axis[0] + (span - width) * fraction, width, limits)


def scroll_axis(axis: Axis, limits: Axis, fraction: float, units_per_pixel: float,
                dx: float, dy: float) -> Axis:
    if abs(dx) > abs(dy):
        return bounded_axis(axis[0] - dx * units_per_pixel, axis[1] - axis[0], limits)
    if not dy:
        return axis
    # Opposite vertical pixel deltas undo one another, independent of event rate.
    return zoom_axis(axis, fraction, exp(-max(-600, min(600, dy)) / 300), limits)
