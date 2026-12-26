from __future__ import annotations

from dataclasses import dataclass, field, replace

import numpy as np
import scipy
from scipy.interpolate import PchipInterpolator
from scipy.ndimage import median_filter
from scipy.signal import savgol_filter

from vibrational_finder.core.incremental_processing import solver_fallback
from vibrational_finder.core.scientific_options import ARPLS_LOG10_LAMBDA, auto_smoothing_window
from vibrational_finder.core.scientific_options import ARPLS_METHOD as ARPLS_METHOD
from vibrational_finder.plugin_api.background import (
    BackgroundResult, BaselineEstimate, Scalar, SpectrumView, build_background_result,
    normalize_parameters,
)

try:
    import pybaselines

    Baseline = pybaselines.Baseline
except Exception:
    pybaselines = None
    Baseline = None


PYBASELINES_METHODS = {"auto", "arpls", "asls", "snip", "rolling_ball"}


def remove_narrow_spikes(
    y: np.ndarray,
    threshold: float = 8.0,
    max_width: int = 2,
    median_window: int = 5,
) -> np.ndarray:
    """Replace isolated positive spikes while preserving broader Raman bands."""
    values = np.asarray(y, dtype=float)
    if len(values) < 7:
        return values.copy()
    median_window = max(3, int(median_window))
    if median_window % 2 == 0:
        median_window += 1
    local_median = median_filter(values, size=median_window, mode="nearest")
    residual = values - local_median
    differences = np.diff(values)
    # A constant slope is not measurement noise.
    scatter = float(np.nanmedian(np.abs(differences - np.nanmedian(differences)))) * 1.4826
    noise = max(scatter, float(np.nanstd(residual)) * 0.15, 1.0e-12)
    candidates = residual > abs(float(threshold)) * noise
    corrected = values.copy()
    index = 0
    while index < len(values):
        if not candidates[index]:
            index += 1
            continue
        end = index + 1
        while end < len(values) and candidates[end]:
            end += 1
        if end - index <= max(1, int(max_width)) and index >= 2 and end + 1 < len(values):
            # A median filter also clips the tips of resolved lines. Keep them
            # when both flanks rise towards the candidate above the noise.
            left = values[index - 1] - values[index - 2]
            right = values[end] - values[end + 1]
            if min(left, right) <= max(2 * scatter, 1.e-12):
                corrected[index:end] = local_median[index:end]
        index = end
    return corrected


def smooth_spectrum_curve(
    y: np.ndarray,
    method: str = "savgol",
    window: int = 9,
    polyorder: int = 2,
    gaussian_sigma: float = 1.0,
) -> np.ndarray:
    if window <= 2 or len(y) < 5:
        return np.asarray(y, dtype=float)
    window = min(int(window), len(y) - 1 if len(y) % 2 == 0 else len(y))
    if window % 2 == 0:
        window -= 1
    if window < 3:
        return np.asarray(y, dtype=float)
    values = np.asarray(y, dtype=float)
    if method == "moving":
        kernel = np.ones(window, dtype=float) / float(window)
        padded = np.pad(values, window // 2, mode="edge")
        return np.convolve(padded, kernel, mode="valid")
    if method == "gaussian":
        sigma = max(0.1, float(gaussian_sigma))
        radius = max(1, int(round(sigma * 4)))
        grid = np.arange(-radius, radius + 1, dtype=float)
        kernel = np.exp(-0.5 * (grid / sigma) ** 2)
        kernel /= float(np.sum(kernel))
        padded = np.pad(values, (radius, radius), mode="edge")
        return np.convolve(padded, kernel, mode="same")[radius:-radius]
    order = max(1, min(int(polyorder), window - 2))
    try:
        return np.asarray(savgol_filter(values, window_length=window, polyorder=order, mode="interp"), dtype=float)
    except Exception:
        solver_fallback()
        kernel = np.ones(window, dtype=float) / float(window)
        padded = np.pad(values, window // 2, mode="edge")
        return np.convolve(padded, kernel, mode="valid")


def estimate_background(
    x,
    y,
    degree: int = 10,
    method: str = "auto",
    *,
    lam: float | None = None,
    asymmetry: float = 0.01,
    half_window: int | None = None,
) -> np.ndarray:
    # Existing array callers retain their numeric path without creating
    # immutable copies of the input or calculated curve.
    return _estimate_background(x, y, degree, method, lam=lam, asymmetry=asymmetry, half_window=half_window).values


def estimate_background_detailed(
    x,
    y,
    degree: int = 10,
    method: str = "auto",
    *,
    lam: float | None = None,
    asymmetry: float = 0.01,
    half_window: int | None = None,
) -> BaselineEstimate:
    calculation = _estimate_background(x, y, degree, method, lam=lam, asymmetry=asymmetry, half_window=half_window)
    backend_version = calculation.backend_version
    if calculation.backend.startswith("pybaselines."):
        # Access provenance only after the numerical method has finished.
        reported_version = getattr(pybaselines, "__version__", None)
        backend_version = reported_version if isinstance(reported_version, str) else None
    return BaselineEstimate(calculation.values, calculation.backend, backend_version,
                            calculation.parameters, calculation.warnings)


def correct_background_arpls(view: SpectrumView, *, log10_lambda: int | None = None) -> BackgroundResult:
    """Run the built-in provider on an immutable spectrum without using the UI."""
    if log10_lambda is None:
        estimate = estimate_background_detailed(view.x, view.y)
    else:
        parameters = normalize_parameters((ARPLS_LOG10_LAMBDA,), {"log10_lambda": log10_lambda})
        estimate = estimate_background_detailed(view.x, view.y, method="arpls", lam=10.0 ** parameters["log10_lambda"])
    return build_background_result(view, estimate)


@dataclass(frozen=True, slots=True)
class _BackgroundComputation:
    values: np.ndarray
    backend: str
    backend_version: str | None
    parameters: dict[str, Scalar] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()

    def warn(self, *warnings: str) -> _BackgroundComputation:
        return replace(self, warnings=(*warnings, *self.warnings))


def _percentile_background(y: np.ndarray, percentile: int, reason: str) -> _BackgroundComputation:
    values = np.full_like(y, float(np.nanpercentile(y, percentile)))
    return _BackgroundComputation(values, "numpy.percentile", np.__version__, {"percentile": percentile}, (reason,))


def _estimate_background(x, y, degree, method, *, lam, asymmetry, half_window) -> _BackgroundComputation:
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    if len(y) < 15:
        return _percentile_background(y, 5, "short_trace")
    try:
        if method == "polynomial":
            background = _chebyshev_background(x, y, degree=degree)
        elif method in PYBASELINES_METHODS:
            background = _pybaselines_background(
                x,
                y,
                method=method,
                lam=lam,
                asymmetry=asymmetry,
                half_window=half_window,
            )
        else:
            background = _local_envelope_background(x, y)
    except Exception:
        solver_fallback()
        try:
            background = _chebyshev_background(x, y, degree=degree).warn("requested_method_failed")
        except Exception:
            background = _percentile_background(y, 15, "chebyshev_failed").warn("requested_method_failed")
    floor = float(np.nanpercentile(y, 1))
    ceiling = float(np.nanpercentile(y, 99.5))
    return replace(background, values=np.clip(background.values, floor, ceiling))


def _pybaselines_background(
    x: np.ndarray,
    y: np.ndarray,
    method: str = "auto",
    *,
    lam: float | None = None,
    asymmetry: float = 0.01,
    half_window: int | None = None,
) -> _BackgroundComputation:
    if Baseline is None:
        return _local_envelope_background(x, y).warn("pybaselines_unavailable")
    if np.all(np.diff(x) >= 0):
        order = None
        xs = x
        ys = y
    else:
        order = np.argsort(x)
        xs = x[order]
        ys = y[order]
    if len(xs) < 15:
        return _percentile_background(y, 5, "short_trace")

    baseline = Baseline(x_data=xs, check_finite=False)
    selected_lam = float(np.clip(lam if lam is not None else len(ys) ** 2.15, 1.0e2, 1.0e10))
    if method in {"auto", "arpls"}:
        background_sorted, _params = baseline.arpls(ys, lam=selected_lam)
        backend, parameters = "pybaselines.arpls", {"lambda": selected_lam}
    elif method == "asls":
        p = float(np.clip(asymmetry, 0.001, 0.5))
        background_sorted, _params = baseline.asls(
            ys,
            lam=selected_lam,
            p=p,
        )
        backend, parameters = "pybaselines.asls", {"lambda": selected_lam, "asymmetry": p}
    elif method == "snip":
        max_half_window = int(half_window) if half_window is not None else max(8, min(80, len(ys) // 90))
        max_half_window = max(2, min(max_half_window, max(2, (len(ys) - 1) // 2)))
        background_sorted, _params = baseline.snip(ys, max_half_window=max_half_window)
        backend, parameters = "pybaselines.snip", {"max_half_window": max_half_window}
    elif method == "rolling_ball":
        selected_half_window = int(half_window) if half_window is not None else max(8, min(120, len(ys) // 60))
        selected_half_window = max(2, min(selected_half_window, max(2, (len(ys) - 1) // 2)))
        background_sorted, _params = baseline.rolling_ball(ys, half_window=selected_half_window)
        backend, parameters = "pybaselines.rolling_ball", {"half_window": selected_half_window}
    else:
        return _local_envelope_background(x, y)

    background_sorted = np.asarray(background_sorted, dtype=float)
    background_sorted = np.minimum(background_sorted, ys + max(float(np.nanstd(ys)) * 0.05, 1.0e-9))
    if order is None:
        background = background_sorted
    else:
        background = np.empty_like(background_sorted)
        background[order] = background_sorted
    return _BackgroundComputation(background, backend, None, parameters)


def _local_envelope_background(x: np.ndarray, y: np.ndarray) -> _BackgroundComputation:
    order = np.argsort(x)
    xs = np.asarray(x[order], dtype=float)
    ys = np.asarray(y[order], dtype=float)
    xmin = float(xs[0])
    xmax = float(xs[-1])
    if xmax <= xmin:
        return _percentile_background(y, 15, "degenerate_grid")

    bin_count = min(140, max(30, len(ys) // 55))
    edges = np.linspace(xmin, xmax, bin_count + 1)
    node_x = [float(xs[0])]
    edge_points = max(8, len(ys) // 120)
    node_y = [float(np.nanmedian(ys[:edge_points]))]

    for left, right in zip(edges[:-1], edges[1:]):
        mask = (xs >= left) & (xs < right)
        if not np.any(mask):
            continue
        local_x = xs[mask]
        local_y = ys[mask]
        peak_cut = float(np.nanpercentile(local_y, 72))
        local_y = local_y[local_y <= peak_cut]
        if len(local_y) == 0:
            continue
        node_x.append(float(np.nanmean(local_x)))
        node_y.append(float(np.nanpercentile(local_y, 55)))

    node_x.append(float(xs[-1]))
    node_y.append(float(np.nanmedian(ys[-edge_points:])))

    node_x = np.asarray(node_x, dtype=float)
    node_y = np.asarray(node_y, dtype=float)
    if len(node_x) < 4:
        return _percentile_background(y, 15, "insufficient_envelope_nodes")

    unique_x, unique_indices = np.unique(node_x, return_index=True)
    node_y = node_y[unique_indices]
    if len(unique_x) < 4:
        return _percentile_background(y, 15, "insufficient_envelope_nodes")

    node_y = _smooth_nodes(node_y, window=7)
    interpolator = PchipInterpolator(unique_x, node_y, extrapolate=True)
    background_sorted = np.asarray(interpolator(xs), dtype=float)
    background_sorted = np.minimum(background_sorted, ys + max(float(np.nanstd(ys)) * 0.08, 1.0e-9))

    background = np.empty_like(background_sorted)
    background[order] = background_sorted
    return _BackgroundComputation(background, "raman.local_envelope", scipy.__version__, {"bins": bin_count})


def _smooth_nodes(values: np.ndarray, window: int = 7) -> np.ndarray:
    values = np.asarray(values, dtype=float)
    if len(values) < window:
        return values
    half = window // 2
    smoothed = np.copy(values)
    for index in range(1, len(values) - 1):
        left = max(0, index - half)
        right = min(len(values), index + half + 1)
        smoothed[index] = float(np.nanmedian(values[left:right]))
    smoothed[0] = values[0]
    smoothed[-1] = values[-1]
    return smoothed


def _chebyshev_background(x: np.ndarray, y: np.ndarray, degree: int = 10) -> _BackgroundComputation:
    xmin = float(np.nanmin(x))
    xmax = float(np.nanmax(x))
    if xmax <= xmin:
        return _percentile_background(y, 15, "degenerate_grid")
    xn = 2.0 * (x - xmin) / (xmax - xmin) - 1.0
    bin_count = min(90, max(18, len(y) // 80))
    edges = np.linspace(xmin, xmax, bin_count + 1)
    node_x = []
    node_y = []
    node_weights = []
    edge_points = max(8, len(y) // 40)
    anchor_points = max(5, len(y) // 180)
    left_anchor = float(np.nanmedian(y[:anchor_points]))
    right_anchor = float(np.nanmedian(y[-anchor_points:]))
    node_x.append(float(x[0]))
    node_y.append(left_anchor)
    node_weights.append(25.0)
    node_x.append(float(np.nanmean(x[:edge_points])))
    node_y.append(float(np.nanpercentile(y[:edge_points], 55)))
    node_weights.append(8.0)
    for left, right in zip(edges[:-1], edges[1:]):
        mask = (x >= left) & (x < right)
        if not np.any(mask):
            continue
        node_x.append(float(np.nanmean(x[mask])))
        node_y.append(float(np.nanpercentile(y[mask], 38)))
        node_weights.append(1.0)
    node_x.append(float(np.nanmean(x[-edge_points:])))
    node_y.append(float(np.nanpercentile(y[-edge_points:], 55)))
    node_weights.append(8.0)
    node_x.append(float(x[-1]))
    node_y.append(right_anchor)
    node_weights.append(25.0)
    if len(node_x) <= 3:
        return _percentile_background(y, 15, "insufficient_fit_nodes")
    node_x = np.asarray(node_x, dtype=float)
    node_y = np.asarray(node_y, dtype=float)
    node_weights = np.asarray(node_weights, dtype=float)
    node_xn = 2.0 * (node_x - xmin) / (xmax - xmin) - 1.0
    fit_degree = min(degree, len(node_x) - 2)
    vandermonde = np.polynomial.chebyshev.chebvander(node_xn, fit_degree)
    hard_anchor_mask = node_weights >= 20.0
    weights = np.copy(node_weights)
    coeffs = np.zeros(fit_degree + 1)
    for _iteration in range(8):
        coeffs, *_rest = np.linalg.lstsq(vandermonde * weights[:, None], node_y * weights, rcond=None)
        residual = node_y - vandermonde @ coeffs
        sigma = max(float(np.nanmedian(np.abs(residual))) * 1.4826, 1.0e-9)
        robust_weights = np.where(residual > sigma * 0.8, 0.35, 1.0)
        robust_weights = np.where(residual < -sigma * 2.0, 0.65, robust_weights)
        robust_weights = np.where(hard_anchor_mask, 1.0, robust_weights)
        weights = node_weights * robust_weights
    values = np.asarray(np.polynomial.chebyshev.chebval(xn, coeffs), dtype=float)
    return _BackgroundComputation(values, "raman.chebyshev", np.__version__, {"degree": fit_degree, "bins": bin_count})
