from __future__ import annotations

import numpy as np

from vibrational_finder.core.incremental_processing import ProcessingStep
from vibrational_finder.core.models import SignalTrace
from vibrational_finder.core.scientific_options import PreprocessingOptions
from vibrational_finder.services.preprocessing_service import estimate_background, remove_narrow_spikes, smooth_spectrum_curve


def moving_average(values: np.ndarray, window: int) -> np.ndarray:
    if window <= 1:
        return values
    window = int(window)
    if window % 2 == 0:
        window += 1
    pad = window // 2
    padded = np.pad(values, pad, mode="edge")
    kernel = np.ones(window, dtype=float) / float(window)
    return np.convolve(padded, kernel, mode="valid")


def polynomial_baseline(x: np.ndarray, y: np.ndarray, order: int) -> np.ndarray:
    if order <= 0 or len(x) <= order + 1:
        return np.zeros_like(y)
    coeff = np.polyfit(x, y, order)
    return np.polyval(coeff, x)


def normalize_y(y: np.ndarray, mode: str, x: np.ndarray | None = None) -> np.ndarray:
    if mode == "none":
        return y
    if mode == "vector":
        norm = float(np.linalg.norm(y))
        return y / norm if norm else y
    if mode == "area":
        coordinates = np.asarray(x, dtype=float) if x is not None else np.arange(len(y), dtype=float)
        if not len(y):
            return y.copy()
        magnitude = np.abs(np.asarray(y, dtype=float))
        # Integrate over positive interval lengths on either axis orientation.
        area = (float(np.dot(np.abs(np.diff(coordinates)), (magnitude[:-1] + magnitude[1:]) / 2))
                if len(y) > 1 else float(magnitude[0]))
        return y / area if area else y
    if mode == "snv":
        centered = y - float(np.nanmean(y))
        deviation = float(np.nanstd(centered))
        return centered / deviation if deviation else centered
    y = y - float(np.nanmin(y))
    maximum = float(np.nanmax(np.abs(y)))
    return y / maximum if maximum else y


def preprocess_spectrum(
    trace: SignalTrace, options: PreprocessingOptions | None = None, *, generation: object = None,
) -> SignalTrace:
    options = options or PreprocessingOptions()
    x = np.asarray(trace.x, dtype=float)
    y = np.asarray(trace.y, dtype=float)
    if options.despike:
        y = remove_narrow_spikes(y)
    processing = ProcessingStep(generation, port="search")
    if options.baseline_method != "none":
        settings = {"degree": max(options.baseline_order, 10), "method": options.baseline_method}
        y = processing.array("background", settings, x, y, trace,
                             lambda: y - estimate_background(x, y, **settings))
        processing = processing.then("corrected")
    elif options.baseline_order > 0:
        y = y - polynomial_baseline(x, y, options.baseline_order)
    if options.smoothing_window > 1:
        settings = dict(method=options.smoothing_method, window=options.smoothing_window,
                        gaussian_sigma=options.gaussian_sigma)
        y = processing.array("smooth", settings, x, y, trace, lambda: smooth_spectrum_curve(y, **settings))
    y = normalize_y(y, options.normalize, x)
    return SignalTrace(
        x=x.tolist(),
        y=y.tolist(),
        kind=trace.kind,
        name=trace.name,
        source_path=trace.source_path,
        x_unit=trace.x_unit,
        y_unit=trace.y_unit,
    )
