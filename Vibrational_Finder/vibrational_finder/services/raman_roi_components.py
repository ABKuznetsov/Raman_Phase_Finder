"""Classify marker evidence in an already-read Raman ROI, without further I/O."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
from math import isfinite
from typing import TYPE_CHECKING

import numpy as np

from vibrational_finder.band_detection import detect_bands, find_peaks
from vibrational_finder.cancellation import checkpoint
from vibrational_finder.core.models import SignalKind, SignalTrace
from vibrational_finder.core.scientific_options import BandDetectionOptions
from vibrational_finder.core.task_runtime import map_calculations, run_core_task

if TYPE_CHECKING:
    from vibrational_finder.services.raman_map_roi import RamanMapRegion, RamanVolumeReader


COMPONENT_CLASSES = ("background", "A", "B", "mixed", "uncertain")


@dataclass(frozen=True, slots=True)
class RamanComponentVolume:
    """Categorical volume in Z/Y/X order with no retained spectral arrays."""

    origin: tuple[int, int, int]
    shape: tuple[int, int, int]
    z_um: tuple[float, ...]
    y_um: tuple[float, ...]
    x_um: tuple[float, ...]
    labels: tuple[tuple[tuple[int, ...], ...], ...]


def classify_roi_components(
    region: RamanMapRegion, *, markers_a: Sequence[float], markers_b: Sequence[float],
    min_span: float, tolerance_cm1: float = 3.0, min_markers: int = 2,
) -> tuple[tuple[int, ...], ...]:
    """Return one class ID per selected pixel in row/column order.

    A and B require separate characteristic bands. A mixed pixel satisfies
    both marker sets in the same spectrum; no concentrations are estimated.
    The user-supplied signal-span gate is in the ROI's intensity units.
    """
    a = tuple(map(float, markers_a))
    b = tuple(map(float, markers_b))
    if type(min_markers) is not int or not 1 <= min_markers <= min(len(a), len(b)):
        raise ValueError("Both marker sets must supply the required number of peaks.")
    if not isfinite(min_span) or min_span < 0:
        raise ValueError("The minimum signal span must be finite and nonnegative.")
    if not isfinite(tolerance_cm1) or tolerance_cm1 <= 0:
        raise ValueError("The marker tolerance must be finite and positive.")
    centers = sorted(a + b)
    if not all(map(isfinite, centers)):
        raise ValueError("Marker centers must be finite Raman shifts.")
    if any(hi - lo <= 2 * tolerance_cm1 for lo, hi in pairwise(centers)):
        raise ValueError("Marker windows may not overlap.")

    axis = list(region.raman_shift)
    low, high = min(axis), max(axis)
    if centers[0] - tolerance_cm1 < low or centers[-1] + tolerance_cm1 > high:
        raise ValueError("The selected Raman shift range must contain both sets of marker windows.")
    if find_peaks is None:
        raise RuntimeError("The built-in SciPy bands detector is unavailable.")

    def analyze() -> tuple[tuple[int, ...], ...]:
        spectra = np.frombuffer(region.payload, dtype={"f32": "<f4", "f64": "<f8"}[region.dtype]).reshape(region.shape)
        options = BandDetectionOptions(
            backend="scipy", direction="positive", min_prominence=0.10, min_width_cm1=4.0, min_distance_cm1=12.0,
        )

        def classify(spectrum: np.ndarray) -> int:
            checkpoint()
            if not np.isfinite(spectrum).all():
                return 4
            span = float(spectrum.max()) - float(spectrum.min())
            if span < min_span:
                return 0
            trace = SignalTrace(axis, spectrum.tolist(), kind=SignalKind.RAMAN, y_unit=region.intensity_unit)
            positions = [band.position for band in detect_bands(trace, options)]

            def has_markers(markers: tuple[float, ...]) -> bool:
                hits = sum(any(abs(position - marker) <= tolerance_cm1 for position in positions) for marker in markers)
                return hits >= min_markers

            label = int(has_markers(a)) + 2 * int(has_markers(b))
            return label or 4

        def classify_row(row):
            return tuple(classify(spectrum) for spectrum in row)

        # Share the read-only plane and return labels only, in original row order.
        _, columns, channels = region.shape
        rows_per_task = max(1, 65_536 // (columns * channels))
        return tuple(map_calculations(classify_row, spectra, block_size=rows_per_task,
                                      memory_bytes=(1 << 20) + 128 * channels))

    return run_core_task(analyze)


def classify_volume_components(
    reader: RamanVolumeReader, *, depths: slice, rows: slice, columns: slice,
    channels: slice = slice(None), markers_a: Sequence[float], markers_b: Sequence[float],
    min_span: float, tolerance_cm1: float = 3.0, min_markers: int = 2,
) -> RamanComponentVolume:
    """Classify a cuboid one cropped spectral plane at a time through Core."""
    indices = reader.depth_indices(depths)

    def read_components(z_index: int):
        checkpoint()
        plane = reader.read_slice(z_index=z_index, rows=rows, columns=columns, channels=channels)
        labels = classify_roi_components(
            plane.region, markers_a=markers_a, markers_b=markers_b,
            min_span=min_span, tolerance_cm1=tolerance_cm1, min_markers=min_markers,
        )
        y0, x0, _ = plane.region.origin
        # Return only coordinates and labels so the payload is dropped here,
        # before the next Core read starts.
        return (y0, x0), plane.y_um, plane.x_um, labels

    def analyze_volume() -> RamanComponentVolume:
        (y0, x0), y, x, first = read_components(indices.start)
        labels = (first,) + tuple(read_components(z_index)[3] for z_index in indices[1:])
        return RamanComponentVolume(
            (indices.start, y0, x0), (len(indices), len(y), len(x)),
            reader.z_um[indices.start:indices.stop], y, x, labels,
        )

    return run_core_task(analyze_volume)
