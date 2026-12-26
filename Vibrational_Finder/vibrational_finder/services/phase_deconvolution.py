from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

import numpy as np
from scipy.ndimage import gaussian_filter1d, median_filter
from scipy.optimize import least_squares, nnls
from scipy.signal import find_peaks, savgol_filter

from vibrational_finder.core.models import SignalKind
from vibrational_finder.core.phase_fit import FittedBand, GAUSSIAN_ID, PhaseSubtractionFit
from vibrational_finder.core.phase_fit import GAUSSIAN_VERSION as GAUSSIAN_VERSION
from vibrational_finder.band_detection import BandDetectionOptions, detect_bands
from vibrational_finder.cancellation import checkpoint
from vibrational_finder.io.phase_subtraction_metadata import (
    PHASE_SUBTRACTION_METADATA as PHASE_SUBTRACTION_METADATA,
    pack_subtraction as pack_subtraction,
    unpack_subtraction as _unpack_subtraction,
)
from vibrational_finder.models import ObservedSpectrum, ReferenceSpectrum, SpectralBand, VibrationalMatchResult
from vibrational_finder.plugins import PEAK_SHAPE, RegisteredContribution, get_registry
from vibrational_finder.plugins.peak_shapes import FWHM_PER_SCALE, PeakShape
from vibrational_finder.raman_gain import GainWindow, gain_band_is_strong
from vibrational_finder.services.preprocessing_service import estimate_background, remove_narrow_spikes


@dataclass(frozen=True, slots=True)
class PhaseDeconvolutionFit:
    x: np.ndarray
    measured: np.ndarray
    main: np.ndarray
    additional: np.ndarray
    scales: tuple[float, float]
    offset: float
    estimated_band_counts: tuple[int, int] | None = None
    ambiguous_band_count: int = 0

    def difference(self, additional_multiplier: float = 1.0) -> np.ndarray:
        """Measured minus the whole model, including the fitted constant."""
        return self.measured - (self.main + self.additional * additional_multiplier + self.offset)


BackgroundTrace = tuple[Sequence[float], Sequence[float]]


def unpack_subtraction(value: str) -> tuple[dict[str, tuple[str, str]], tuple[FittedBand, ...], BackgroundTrace | None]:
    phases, bands, background = _unpack_subtraction(value)
    if background is None:
        return phases, bands, None
    x, y = background
    return phases, bands, (np.asarray(x, dtype=float), np.asarray(y, dtype=float))


def _ordered_points(spectrum: ObservedSpectrum) -> tuple[np.ndarray, np.ndarray]:
    x, y = np.asarray(spectrum.x, dtype=float), np.asarray(spectrum.y, dtype=float)
    if x.ndim != 1 or x.shape != y.shape or x.size < 2 or not np.isfinite(x).all() or not np.isfinite(y).all():
        raise ValueError(f"{spectrum.name or spectrum.id} must contain at least two finite paired points.")
    order = np.argsort(x)
    x, y = x[order], y[order]
    if np.any(np.diff(x) == 0):
        raise ValueError(f"{spectrum.name or spectrum.id} contains duplicate coordinates.")
    return x, y


def _fit_band_curves(x, excess, indices, widths, prominences, model: PeakShape):
    """Fit independent peak widths jointly wherever their windows overlap."""
    centers = x[indices]
    step = float(np.median(np.diff(x)))
    sigma = np.maximum(widths / FWHM_PER_SCALE, step / 2)
    shift = np.minimum(np.maximum(sigma, step), 8.0)
    if len(centers) > 1:
        gap = np.diff(centers) * .4
        shift[:-1] = np.minimum(shift[:-1], gap)
        shift[1:] = np.minimum(shift[1:], gap)
    radii = 6 * widths + shift
    left = np.searchsorted(x, centers - radii)
    right = np.searchsorted(x, centers + radii, side="right")
    interval_order = np.argsort(left, kind="stable")
    start = 0
    while start < len(centers):
        checkpoint()
        first = interval_order[start]
        end, low, high = start + 1, left[first], right[first]
        while end < len(centers) and left[interval_order[end]] <= high:
            high = max(high, right[interval_order[end]])
            end += 1
        group = interval_order[start:end]
        points = x[low:high]
        heights = np.maximum(prominences[group], 0.25 * excess[indices[group]])
        initial = np.column_stack((heights, centers[group], sigma[group]))
        lower = np.column_stack((np.zeros(end - start), centers[group] - shift[group], sigma[group] * .45))
        upper = np.column_stack((np.maximum(excess[indices[group]], heights) * 2,
                                 centers[group] + shift[group], sigma[group] * 3.5))
        for parameter in model.parameters:
            initial = np.column_stack((initial, np.full(end - start, parameter.initial)))
            lower = np.column_stack((lower, np.full(end - start, parameter.lower)))
            upper = np.column_stack((upper, np.full(end - start, parameter.upper)))
        n_parameters = initial.shape[1]

        def terms(parameters):
            amplitude, center, spread, *extra = parameters.reshape(-1, n_parameters).T
            distance = (points[:, None] - center) / spread
            shape, slope, partials = model.evaluate(distance, tuple(extra))
            return amplitude, spread, distance, shape, slope, partials

        def residual(parameters):
            checkpoint()
            amplitude, _, _, shape, _, _ = terms(parameters)
            return (shape * amplitude).sum(axis=1) - excess[low:high]

        def jacobian(parameters):
            amplitude, spread, distance, shape, slope, partials = terms(parameters)
            center_derivative = -amplitude * slope / spread
            return np.stack(
                (shape, center_derivative, center_derivative * distance, *(amplitude * p for p in partials)),
                axis=-1,
            ).reshape(len(points), -1)

        if len(points) >= initial.size:
            parameters = least_squares(residual, initial.ravel(), jac=jacobian,
                                       bounds=(lower.ravel(), upper.ravel()), max_nfev=70,
                                       x_scale="jac").x.reshape(-1, n_parameters)
        else:
            parameters = initial
        for index, (amplitude, center, spread, *extra) in zip(group, parameters, strict=True):
            radius = model.radius * spread
            lo, hi = np.searchsorted(x, (center - radius, center + radius))
            window = slice(lo, hi)
            distance = (x[window] - center) / spread
            shape, _, _ = model.evaluate(distance, tuple(extra))
            fit_parameters = (("height", float(amplitude)), ("center_cm1", float(center)),
                              ("fwhm_cm1", float(spread * FWHM_PER_SCALE)),
                              *((item.name, float(value)) for item, value in zip(model.parameters, extra, strict=True)))
            yield index, window, amplitude * shape, fit_parameters
        start = end


def phase_reference_input(
    result: VibrationalMatchResult,
) -> tuple[Sequence[SpectralBand], ReferenceSpectrum | None]:
    candidate = result.candidate
    reference = candidate.reference
    bands = result.reference_bands or (candidate.band_set.bands if candidate.band_set else [])
    if not bands and reference is not None and reference.band_set is not None:
        bands = reference.band_set.bands
    return bands, reference if not bands else None


def phase_reference_bands(
    spectrum: ObservedSpectrum, selected: Sequence[VibrationalMatchResult],
) -> dict[str, tuple[SpectralBand, ...]]:
    phases = {}
    for result in selected:
        checkpoint()
        bands, reference = phase_reference_input(result)
        if reference is not None and reference.x_unit == spectrum.x_unit:
            bands = detect_bands(reference, BandDetectionOptions(backend="scipy"))
        # Match keeps the original card coordinates. Align once in measured space.
        shift = result.score.x_shift
        if not np.isfinite(shift):
            raise ValueError("Invalid reference alignment shift.")
        usable = tuple(replace(band, position=band.position + shift)
                       for band in bands if np.isfinite(band.position))
        if usable:
            phases[result.candidate.key] = usable
    return phases


def _subtraction_signal(observed: ObservedSpectrum):
    if observed.x_unit.strip().lower() not in {"cm-1", "cm^-1", "cm⁻¹", "1/cm"}:
        raise ValueError("Band-based deconvolution requires measured coordinates in cm⁻¹.")
    x, y = _ordered_points(observed)
    sign = -1 if observed.kind == SignalKind.FTIR and observed.y_unit.strip().lower() in {
        "%t", "%r", "transmittance", "reflectance",
    } else 1
    signed_y = sign * y
    background = estimate_background(x, signed_y, method="arpls")
    return x, y, sign, background


def _resolve_phase_bands(x, signal, phases):
    prominence_floor = max(float(np.ptp(signal)) * 0.015, 4 * float(np.median(np.abs(np.diff(signal)))))
    indices, props = find_peaks(signal, prominence=prominence_floor, width=1.5)
    samples = np.arange(x.size)
    widths = np.interp(props["right_ips"], samples, x) - np.interp(props["left_ips"], samples, x)
    return indices, widths, props["prominences"], _assign_phase_bands(x, indices, widths, phases)


def _assign_phase_bands(x, indices, widths, phases):
    centers = x[indices]
    claimed_by: list[dict[str, SpectralBand]] = [{} for _ in centers]
    uncertain: set[int] = set()
    tolerances = np.maximum(8.0, widths / 2)
    for phase, bands in phases.items():
        checkpoint()
        for band in bands:
            position = band.position
            if not np.isfinite(position) or not x[0] <= position <= x[-1]:
                continue
            distances = np.abs(centers - position)
            eligible = distances <= tolerances
            if not eligible.any():
                continue
            nearest = np.flatnonzero(eligible & np.isclose(distances, distances[eligible].min()))
            if len(nearest) == 1:
                i = nearest[0]
                existing = claimed_by[i].get(phase)
                if existing is None or distances[i] < abs(centers[i] - existing.position):
                    claimed_by[i][phase] = band
            else:
                uncertain.update(nearest.tolist())
    assignments = []
    for i, owners in enumerate(claimed_by):
        ambiguous = i in uncertain or len(owners) > 1
        key, band = next(iter(owners.items())) if len(owners) == 1 and not ambiguous else (None, None)
        assignments.append((key, band, ambiguous))
    return assignments


def _above_gain_noise(prominence, sigma):
    # Compare baseline-relative peak prominence with noise in the original
    # measurement units, including peaks recovered by the multiscale pass.
    return prominence > 3. * sigma


def _weak_residual_bands(x, raw, signal, phases, sigma, dx, window):
    """Screen independent maxima outside known lines when the narrow pass is empty."""
    if len(x) < 40 or dx <= 0 or sigma <= 0:
        return []
    accepted = [band.position for bands in phases.values() for band in bands]
    if not accepted:
        return []
    # Keep the original noise estimate. MAD after smoothing alone understates
    # correlated noise and can turn baseline structure into apparent peaks.
    # Limit isolated detector spikes before convolution spreads them across a peak.
    raw = np.minimum(raw, signal + 4 * sigma)
    result = []
    for scale in (1., 1.5, 3., 6.):
        radius = min(40., scale / dx)
        if radius < 1:
            continue
        smooth = gaussian_filter1d(raw, radius)
        detail = smooth - gaussian_filter1d(smooth, 4 * radius)
        noise = max(sigma / np.sqrt(2 * np.sqrt(np.pi) * radius),
                    1.4826 * np.median(np.abs(detail - np.median(detail))))
        cutoff = max(5.5 * noise, .01 * np.ptp(signal))
        indices, props = find_peaks(detail, height=cutoff, prominence=cutoff, width=2 * radius)
        for j, i in enumerate(indices):
            if not _above_gain_noise(props["prominences"][j], sigma):
                continue
            center = float(x[i])
            width = float(props["widths"][j] * dx)
            if not window.includes(center) or min(abs(center - p) for p in accepted) <= max(8., width):
                continue
            if any(abs(b.position - center) <= max(width, b.width) for b in result):
                continue
            k = int(round(radius))
            if i < 4 * k or len(x) - i <= 4 * k:
                continue
            # Verify the peak on both flanks of the original unsmoothed scan.
            # A single detector spike must not raise the central estimate.
            height = np.median(raw[i-k:i+k+1])
            flanks = (np.mean(raw[i+s*k-k:i+s*k+k+1]) for s in (-3, 3))
            if height - max(flanks) < 3 * sigma / np.sqrt(k):
                continue
            result.append(SpectralBand(position=center, intensity=1., width=width,
                                       prominence=float(props["prominences"][j]), confidence=1.))
    return sorted(result, key=lambda band: band.position)


def curvature_noise(y):
    curvature = np.diff(y, n=2)
    return 1.4826 * np.median(np.abs(curvature - np.median(curvature))) / np.sqrt(6.)


def use_gain_median(observed, *, background_corrected=False):
    """Protect narrow Raman lines on the search copy only."""
    x, y = _ordered_points(observed)
    if len(x) < 15:
        return True
    clean = remove_narrow_spikes(y)
    if not background_corrected:
        clean = clean - estimate_background(x, clean, method="arpls")
    smooth = gaussian_filter1d(clean, 1.)
    scale = np.quantile(smooth, .999) - np.quantile(smooth, .05)
    _, properties = find_peaks(smooth, width=1.5, distance=3,
                               prominence=max(3 * curvature_noise(y), .035 * scale))
    widths = properties["widths"]
    return not len(widths) or bool(np.median(widths) * np.median(np.diff(x)) > 10.)


def retained_raman_evidence(
    observed: ObservedSpectrum, phases: Mapping[str, Sequence[SpectralBand]], *, background_corrected: bool = False,
    use_median: bool = True,
) -> tuple[list[SpectralBand], GainWindow]:
    """Find independently supported Raman bands before subtracting known phases.

    Do not redetect on the corrected trace: a fitted peak's remaining shoulders or
    newly prominent noise must not be counted as independent bands. A baseline
    already removed by user-applied processing must not be estimated again.
    """
    if observed.x_unit.strip().lower() not in {"cm-1", "cm^-1", "cm⁻¹", "1/cm"}:
        raise ValueError("Band-based deconvolution requires measured coordinates in cm⁻¹.")
    x, y = _ordered_points(observed)
    measured = (float(x[0]), float(x[-1]))
    if len(x) < 7:
        return [], GainWindow(measured)
    dx = float(np.median(np.diff(x)))
    despiked = median_filter(y, size=3) if use_median else y
    background = 0.0 if background_corrected else estimate_background(x, despiked, method="arpls")
    signal = despiked - background
    width = min(21, max(5, int(round(2.4 / dx)) | 1))
    wide = min(31, max(width + 2, int(round(4 / dx)) | 1))
    maximum = len(x) if len(x) % 2 else len(x) - 1
    light = savgol_filter(signal, min(width, maximum), 2)
    broad = savgol_filter(signal, min(wide, maximum), 2)
    # On a near-noiseless trace, solver roundoff can exceed the local MAD.
    min_prominence = np.sqrt(np.finfo(float).eps) * np.ptp(signal)
    indices, props = find_peaks(light, prominence=min_prominence, width=max(2.4, 1.4 / dx))
    stable, _ = find_peaks(broad)
    raw = y - background
    noise_floor = np.finfo(float).eps * float(np.max(np.abs(y)))
    noise_factor = 1.4826 / np.sqrt(2)
    threshold = 5.5

    def local_trace(position: float) -> np.ndarray:
        lo, hi = np.searchsorted(x, [position - max(28., 12 * dx), position + max(28., 12 * dx)])
        return raw[lo:hi]

    def noise_from_diffs(diffs: np.ndarray) -> float:
        return max(float(noise_factor * np.median(np.abs(diffs - np.median(diffs)))), noise_floor)

    # A quiet flank can promote minute ripples to strong evidence. Conversely,
    # slopes on both sides of a broad peak can inflate the local noise estimate.
    # Bound it using the robust second-difference noise of the full trace.
    sigma = curvature_noise(raw)
    dynamic_floor = float(np.ptp(signal)) * .01
    # For noisy scans the peak detector sees the smoothed trace. Estimate
    # its actual noise outside broad structures from the two smoothing scales.
    noise_cap = max(2. * sigma, dynamic_floor / threshold)
    if sigma > dynamic_floor:
        detail = light - broad
        detail_noise = 1.4826 * np.median(np.abs(detail - np.median(detail)))
        noise_cap = max(.65 * sigma, min(noise_cap, 2. * detail_noise))
    good = []
    for j, i in enumerate(indices):
        noise = noise_from_diffs(np.diff(local_trace(x[i])))
        consistent_center = np.any(abs(x[stable] - x[i]) < max(2.2, 2 * dx))
        required = max(dynamic_floor, threshold * min(noise, noise_cap))
        if props["prominences"][j] >= required and signal[i] > 2.5 * sigma and consistent_center:
            good.append(j)
    indices = indices[good]
    widths = np.interp(props["right_ips"][good], np.arange(len(x)), x) - np.interp(props["left_ips"][good], np.arange(len(x)), x)
    assignments = _assign_phase_bands(x, indices, widths, phases)
    bands, masked = [], []
    for i, fwhm, prominence, (key, _band, ambiguous) in zip(indices, widths, props["prominences"][good], assignments, strict=True):
        position = float(x[i])
        if key is None and not ambiguous:
            # Adjacent differences underestimate correlated background. Check on
            # the scale of this peak as well, without discarding weak evidence.
            lag = max(2, int(round(max(fwhm, 3.) / dx)))
            inner = 1.5 * fwhm
            outer = max(28., 3. * fwhm, inner + (lag + 8) * dx)
            lo, left, right, hi = np.searchsorted(x, [position - outer, position - inner,
                                                     position + inner, position + outer])
            # Neither flank includes the candidate itself; never form a
            # difference across the excluded peak.
            diffs = np.concatenate((raw[lo + lag:left] - raw[lo:left - lag] if left - lo > lag else [],
                                    raw[right + lag:hi] - raw[right:hi - lag] if hi - right > lag else []))
            strong = diffs.size >= 6 and prominence >= threshold * min(noise_cap, noise_from_diffs(diffs))
            bands.append(SpectralBand(position=position, intensity=1., width=float(fwhm),
                                      prominence=float(prominence), confidence=1. if strong else .25))
        else:
            # A broad accepted band can obscure other lines across its FWHM.
            # Keep separately resolved maxima outside this exclusion interval.
            half_width = max(float(fwhm) / 2, 1.7)
            masked.append((position - half_width, position + half_width))
    if bands and masked:
        centers = np.array([b.position for b in bands])
        for k, (low, high) in enumerate(masked):
            center = (low + high) / 2
            idx = centers.searchsorted(center)
            if idx:
                low = max(low, (center + centers[idx - 1]) / 2)
            if idx < len(centers):
                high = min(high, (center + centers[idx]) / 2)
            masked[k] = (float(low), float(high))
    window = GainWindow(measured, tuple(masked))
    bands = [b for b in bands if _above_gain_noise(b.prominence, sigma)]
    if phases and not any(gain_band_is_strong(b) for b in bands):
        recovered = _weak_residual_bands(x, raw, signal, phases, sigma, dx, window)
        if recovered:
            return recovered, window
    return bands, window


def fit_known_phase_subtraction(
    observed: ObservedSpectrum,
    phases: Mapping[str, Sequence[SpectralBand]],
    subtract: set[str],
    *,
    peak_shape: RegisteredContribution | None = None,
) -> PhaseSubtractionFit:
    """Model measured bands; subtract only uniquely assigned bands of selected phases."""
    if not subtract <= phases.keys():
        raise ValueError("A selected phase is no longer available.")
    if peak_shape is None:
        peak_shape = get_registry().resolve(PEAK_SHAPE, GAUSSIAN_ID)
    model = peak_shape.contribution.implementation
    if peak_shape.contribution.slot != PEAK_SHAPE or not isinstance(model, PeakShape):
        raise ValueError(f"{peak_shape.contribution.label} is not a peak-shape implementation.")
    x, y, sign, background = _subtraction_signal(observed)
    checkpoint()
    signal = sign * y - background
    indices, widths, prominences, assignments = _resolve_phase_bands(x, signal, phases)
    total_removed, total_retained = np.zeros_like(y), np.zeros_like(y)
    modeled = []
    curves = _fit_band_curves(x, signal, indices, widths, prominences, model)
    for i, segment, component, fit_parameters in curves:
        key, band, ambiguous = assignments[i]
        removed = key in subtract
        (total_removed if removed else total_retained)[segment] += component
        modeled.append((i, key, band, ambiguous, removed, segment, component, fit_parameters))
    # Reserve the estimated contribution of retained bands as well as background.
    # Noise can already lie below the baseline; never push it any further down.
    removal = np.minimum(total_removed, np.maximum(signal - total_retained, 0.0))
    fraction = np.divide(removal, total_removed, out=np.zeros_like(removal), where=total_removed > 0)
    fitted = []
    for i, key, band, ambiguous, removed, segment, component, fit_parameters in sorted(modeled, key=lambda row: row[0]):
        contribution = component * fraction[segment] if removed else component
        fitted.append(FittedBand(
            float(x[indices[i]]), key, (band.mode or band.symmetry or "") if band else "",
            (band.assignment or "") if band else "", ambiguous, removed, float(sign * background[indices[i]]),
            tuple(x[segment].tolist()), tuple((sign * contribution).tolist()),
            fit_parameters,
        ))
    return PhaseSubtractionFit(x, y, y - sign * removal, tuple(fitted), sign * background,
                               peak_shape.contribution.id, peak_shape.plugin_version)


def estimate_phase_deconvolution_from_bands(
    observed: ObservedSpectrum,
    main_bands: Sequence[SpectralBand],
    additional_bands: Sequence[SpectralBand],
) -> PhaseDeconvolutionFit:
    phases = {"main": main_bands, "additional": additional_bands}
    if any(not any(np.isfinite(band.position) for band in bands) for bands in phases.values()):
        raise ValueError("Both phases need at least one usable reference band or a measured profile.")
    fit = fit_known_phase_subtraction(observed, phases, set(phases))
    x, y = fit.x, fit.measured
    components = np.zeros((2, x.size))
    counts = [0, 0]
    for band in fit.bands:
        if band.phase_key is not None:
            phase = 0 if band.phase_key == "main" else 1
            components[phase, np.searchsorted(x, band.curve_x)] += band.curve_y
            counts[phase] += 1
    if not any(counts):
        raise ValueError("No resolved band could be assigned uniquely; shared bands were left unchanged.")
    untouched = y[np.all(components == 0.0, axis=0)]
    offset = float(np.median(untouched)) if untouched.size else 0.0
    return PhaseDeconvolutionFit(
        x, y, components[0], components[1], (float(counts[0] > 0), float(counts[1] > 0)), offset,
        estimated_band_counts=(counts[0], counts[1]),
        ambiguous_band_count=sum(band.ambiguous for band in fit.bands),
    )


def fit_phase_deconvolution(
    observed: ObservedSpectrum,
    main_reference: ObservedSpectrum,
    additional_reference: ObservedSpectrum,
) -> PhaseDeconvolutionFit:
    """Fit one constant and two nonnegative profile scales over common measured coordinates."""
    traces = (observed, main_reference, additional_reference)
    if len({item.id for item in traces}) != 3:
        raise ValueError("Choose two distinct phase references other than the measured spectrum.")
    if any(item.kind != observed.kind for item in traces[1:]):
        raise ValueError("Both references must use the same method as the measured spectrum.")
    if any((item.x_unit, item.y_unit) != (observed.x_unit, observed.y_unit) for item in traces[1:]):
        raise ValueError("Both references must use the same coordinate and intensity units.")

    x, y = _ordered_points(observed)
    reference_data = [_ordered_points(item) for item in traces[1:]]
    lower = max(rx[0] for rx, _ in reference_data)
    upper = min(rx[-1] for rx, _ in reference_data)
    mask = (x >= lower) & (x <= upper)
    if np.count_nonzero(mask) < 4:
        raise ValueError("The spectra need at least four measured points in their common range.")
    x, y = x[mask], y[mask]
    profiles = np.column_stack([np.interp(x, rx, ry) for rx, ry in reference_data])
    means = profiles.mean(axis=0)
    centered = profiles - means
    norms = np.linalg.norm(centered, axis=0)
    if np.any(norms <= 0) or not np.all(np.isfinite(norms)):
        raise ValueError("Both references must have varying intensity within the common range.")
    design = centered / norms
    # Close to proportional shapes cannot support distinct phase assignments reliably.
    if np.linalg.matrix_rank(design, tol=1e-6) < 2:
        raise ValueError("The reference profiles are too similar to separate in the common range.")
    mean_y = float(y.mean())
    coefficients, _ = nnls(design, y - mean_y)
    scales = coefficients / norms
    offset = mean_y - float(means @ scales)
    return PhaseDeconvolutionFit(
        x, y, profiles[:, 0] * scales[0], profiles[:, 1] * scales[1],
        (float(scales[0]), float(scales[1])), offset,
    )
