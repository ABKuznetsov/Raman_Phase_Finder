from __future__ import annotations

from vibrational_finder.core.axis_units import require_shift
from vibrational_finder.core.gain_types import shift_grid

import numpy as np

from vibrational_finder.core.matching_base import weighted_score
from vibrational_finder.cancellation import checkpoint
from vibrational_finder.core.models import MatchScore, SignalTrace
from vibrational_finder.core.scientific_options import MatchingOptions
from vibrational_finder.core.task_runtime import map_calculations
from vibrational_finder.band_detection import detect_bands, extract_reference_band_set
from vibrational_finder.models import CompoundCandidate, ReferenceSpectrum, SpectralBand, VibrationalMatchResult
from vibrational_finder.preprocessing import preprocess_spectrum
from vibrational_finder.raman_gain import GainWindow, compare_gain_bands


def _safe_corr(a: np.ndarray, b: np.ndarray) -> float:
    if len(a) < 2 or len(b) < 2:
        return 0.0
    if float(np.nanstd(a)) == 0.0 or float(np.nanstd(b)) == 0.0:
        return 0.0
    return float(np.corrcoef(a, b)[0, 1])


def _interpolated_correlation(ox, oy, rx, ry) -> float:
    mask = (ox >= rx[0]) & (ox <= rx[-1])
    if int(np.sum(mask)) < 3:
        return 0.0
    interp = np.interp(ox[mask], rx, ry)
    corr = _safe_corr(oy[mask], interp)
    return max(0.0, corr) * 100.0


def _best_shift(observed: SignalTrace, reference: SignalTrace, options: MatchingOptions) -> tuple[float, float]:
    # Convert the two profiles once for the entire shift search.
    ox = np.asarray(observed.x, dtype=float)
    oy = np.asarray(observed.y, dtype=float)
    rx = np.asarray(reference.x, dtype=float)
    ry = np.asarray(reference.y, dtype=float)
    valid = np.isfinite(ox) & np.isfinite(oy)
    ox, oy = ox[valid], oy[valid]
    valid = np.isfinite(rx) & np.isfinite(ry)
    rx, ry = rx[valid], ry[valid]
    if not np.all(np.diff(rx) > 0):
        # np.interp needs increasing coordinates. Average replicate measurements.
        rx, groups = np.unique(rx, return_inverse=True)
        ry = np.bincount(groups, weights=ry) / np.bincount(groups)
    if len(rx) < 2 or len(ox) < 3:
        return 0.0, 0.0
    shifts = shift_grid(options.max_shift_cm1, options.shift_step_cm1)
    scored = [(float(shift), _interpolated_correlation(ox, oy, rx + shift, ry)) for shift in shifts]
    return max(scored, key=lambda item: item[1])


def _match_bands(
    observed_bands: list[SpectralBand],
    reference_bands: list[SpectralBand],
    shift: float,
    tolerance: float,
) -> tuple[list[tuple[SpectralBand, SpectralBand, float]], list[SpectralBand]]:
    unused_reference = set(range(len(reference_bands)))
    matches: list[tuple[SpectralBand, SpectralBand, float]] = []
    unassigned: list[SpectralBand] = []
    for observed in sorted(observed_bands, key=lambda band: band.intensity, reverse=True):
        best_index: int | None = None
        best_delta = tolerance
        for index in unused_reference:
            reference = reference_bands[index]
            delta = abs(observed.position - (reference.position + shift))
            if delta <= best_delta:
                best_index = index
                best_delta = delta
        if best_index is None:
            unassigned.append(observed)
            continue
        reference = reference_bands[best_index]
        unused_reference.remove(best_index)
        matches.append((observed, reference, best_delta))
    return matches, unassigned


def _match_bands_optimal(
    observed_bands: list[SpectralBand],
    reference_bands: list[SpectralBand],
    shift: float,
    tolerance: float,
) -> tuple[list[tuple[SpectralBand, SpectralBand, float]], list[SpectralBand]]:
    if not observed_bands or not reference_bands:
        return [], list(observed_bands)
    from scipy.optimize import linear_sum_assignment

    scale = max(float(tolerance), 1.0e-9)
    observed_x = np.asarray([band.position for band in observed_bands], dtype=float)
    reference_x = np.asarray([band.position for band in reference_bands], dtype=float)
    deltas = np.abs(observed_x[:, None] - (reference_x[None, :] + shift))
    costs = np.where(deltas <= tolerance, deltas / scale, 1.0e6)
    observed_indices, reference_indices = linear_sum_assignment(costs)
    matches: list[tuple[SpectralBand, SpectralBand, float]] = []
    matched_observed: set[int] = set()
    for observed_index, reference_index in zip(observed_indices.tolist(), reference_indices.tolist()):
        if costs[observed_index, reference_index] >= 1.0e6:
            continue
        matched_observed.add(observed_index)
        matches.append(
            (
                observed_bands[observed_index],
                reference_bands[reference_index],
                float(deltas[observed_index, reference_index]),
            )
        )
    unassigned = [band for index, band in enumerate(observed_bands) if index not in matched_observed]
    return matches, unassigned


def _symmetric_coverage(
    matches: list[tuple[SpectralBand, SpectralBand, float]],
    observed_bands: list[SpectralBand],
    reference_bands: list[SpectralBand],
) -> float:
    observed_fraction = len(matches) / max(len(observed_bands), 1)
    if _has_informative_reference_intensity(reference_bands):
        total_reference = sum(max(float(band.intensity), 0.0) for band in reference_bands)
        matched_reference = sum(max(float(reference.intensity), 0.0) for _observed, reference, _delta in matches)
        reference_fraction = matched_reference / total_reference if total_reference > 0.0 else 0.0
    else:
        reference_fraction = len(matches) / max(len(reference_bands), 1)
    denominator = observed_fraction + reference_fraction
    return 0.0 if denominator <= 0.0 else 200.0 * observed_fraction * reference_fraction / denominator


def _best_band_shift(
    observed_bands: list[SpectralBand],
    reference_bands: list[SpectralBand],
    options: MatchingOptions,
) -> float:
    if not observed_bands or not reference_bands or options.max_shift_cm1 <= 0:
        return 0.0
    shifts = shift_grid(options.max_shift_cm1, options.shift_step_cm1)
    scored = []
    for shift in shifts:
        matcher = _match_bands_optimal if options.symmetric_reference_evidence else _match_bands
        matches, _unassigned = matcher(observed_bands, reference_bands, float(shift), options.tolerance_cm1)
        quality = sum(1.0 - delta / max(options.tolerance_cm1, 1.0e-9) for _obs, _ref, delta in matches)
        scored.append((len(matches), quality, -abs(float(shift)), float(shift)))
    return max(scored)[3]


def _has_informative_reference_intensity(reference_bands: list[SpectralBand]) -> bool:
    values = np.asarray([max(float(band.intensity), 0.0) for band in reference_bands], dtype=float)
    values = values[np.isfinite(values)]
    if values.size < 2:
        return False
    scale = float(np.nanmax(values))
    if scale <= 0.0:
        return False
    return float(np.nanstd(values) / scale) > 0.05


def score_candidate(
    observed: SignalTrace,
    candidate: CompoundCandidate,
    options: MatchingOptions | None = None,
    *,
    observed_processed: SignalTrace | None = None,
    observed_bands: list[SpectralBand] | None = None,
    cache_bands: bool = True,
) -> VibrationalMatchResult:
    checkpoint()
    options = options or MatchingOptions()
    require_shift(observed.x_unit)
    if candidate.reference is not None:
        require_shift(candidate.reference.x_unit, "Reference")
    reference_band_set = candidate.band_set
    if reference_band_set is None and candidate.reference is not None:
        reference_band_set = candidate.reference.band_set
    if candidate.reference is None and reference_band_set is None:
        score = MatchScore(total_features=0)
        return VibrationalMatchResult(candidate=candidate, score=score)
    if observed_processed is None:
        observed_processed = preprocess_spectrum(observed, options.preprocessing)
    if observed_bands is None:
        observed_bands = detect_bands(observed_processed, options.band_detection)
    reference_processed = None
    correlation_score = 0.0
    if candidate.reference is not None:
        reference_processed = preprocess_spectrum(candidate.reference, options.preprocessing)
        if reference_band_set is None:
            origin = str(candidate.metadata.get("origin", "experimental") or "experimental")
            reference_band_set = extract_reference_band_set(reference_processed, options.band_detection, origin=origin)
            if cache_bands:
                candidate.band_set = reference_band_set
                candidate.reference.band_set = reference_band_set
    reference_bands = list(reference_band_set.bands) if reference_band_set is not None else []
    if options.position_only:
        gain = compare_gain_bands(
            observed_bands, reference_bands, window=options.gain_window or GainWindow.from_coordinates(observed.x),
            max_shift=options.max_shift_cm1, shift_step=options.shift_step_cm1, use_evidence_confidence=True,
        )
        shift = gain.shift
        matches = [(observed_bands[i], reference_bands[j], delta) for i, j, delta in gain.pairs]
        paired = {i for i, _j, _delta in gain.pairs}
        unassigned = [band for i, band in enumerate(observed_bands) if i not in paired]
    else:
        if reference_processed is not None:
            shift, correlation_score = _best_shift(observed_processed, reference_processed, options)
        else:
            shift = _best_band_shift(observed_bands, reference_bands, options)
        matcher = _match_bands_optimal if options.symmetric_reference_evidence else _match_bands
        matches, unassigned = matcher(observed_bands, reference_bands, shift, options.tolerance_cm1)
    total = max(len(observed_bands), 1)
    coverage = (
        _symmetric_coverage(matches, observed_bands, reference_bands)
        if options.symmetric_reference_evidence and not options.position_only
        else len(matches) / total * 100.0
    )
    has_reference_intensity = not options.position_only and _has_informative_reference_intensity(reference_bands)
    if matches:
        position = 100.0 - np.mean([delta / max(options.tolerance_cm1, 1e-9) * 100.0 for _, _, delta in matches])
        if options.position_only:
            intensity = 0.0
        elif has_reference_intensity:
            intensity_errors = [
                abs(obs.intensity - ref.intensity) / max(abs(obs.intensity), abs(ref.intensity), 1e-9)
                for obs, ref, _ in matches
            ]
            intensity = 100.0 - float(np.mean(intensity_errors) * 100.0)
        else:
            intensity = float(position)
    else:
        position = 0.0
        intensity = 0.0
    weights = (0.35, 0.2, 0.3, 0.15)
    if not has_reference_intensity:
        weights = (0.45, 0.0, 0.35, 0.2) if reference_processed is not None else (0.75, 0.0, 0.0, 0.25)
    score = weighted_score(
        position=float(position),
        intensity=float(intensity),
        correlation=float(correlation_score),
        coverage=float(coverage),
        weights=weights,
    )
    if options.position_only:
        score.combined = gain.quality
    score.matched_features = len(matches)
    score.total_features = len(observed_bands)
    score.x_shift = shift
    aligned = None
    if reference_processed is not None and candidate.reference is not None:
        aligned = ReferenceSpectrum(
            x=(np.asarray(reference_processed.x, dtype=float) + shift).tolist(),
            y=list(reference_processed.y),
            kind=candidate.reference.kind,
            name=candidate.reference.name,
            source_path=candidate.reference.source_path,
            record=candidate.reference.record,
            band_set=reference_band_set,
        )
    reference_indexes = {id(band): index for index, band in enumerate(reference_bands)}
    return VibrationalMatchResult(
        candidate=candidate,
        score=score,
        observed_bands=observed_bands,
        reference_bands=reference_bands,
        unassigned_bands=unassigned,
        aligned_reference=aligned,
        matched_peak_pairs=[(reference_indexes[id(ref)], float(obs.position)) for obs, ref, _ in matches],
        score_terms=(("max_shift", options.max_shift_cm1), ("step", options.shift_step_cm1)) + (
            (("base", gain.quality),) if options.position_only else
            (("tolerance", options.tolerance_cm1), ("intensity", score.intensity),
             ("correlation", score.correlation), *zip(("wp", "wi", "wr", "wc"), weights))),
    )


def rank_candidates(
    observed: SignalTrace,
    candidates: list[CompoundCandidate],
    options: MatchingOptions | None = None,
    *,
    observed_processed: SignalTrace | None = None,
    observed_bands: list[SpectralBand] | None = None,
) -> list[VibrationalMatchResult]:
    require_shift(observed.x_unit)
    options = options or MatchingOptions()
    if observed_processed is None:
        observed_processed = preprocess_spectrum(observed, options.preprocessing)
    if observed_bands is None:
        observed_bands = detect_bands(observed_processed, options.band_detection)
    references = [card.reference for card in candidates if card.reference is not None]
    # Two cards may share a profile. Preserve their original sequential cache semantics.
    shared = len({id(ref) for ref in references}) != len(references)

    def compare(candidate):
        return score_candidate(observed, candidate, options, observed_processed=observed_processed,
                               observed_bands=observed_bands, cache_bands=shared)

    if shared or not references:
        results = [compare(card) for card in candidates]
    else:
        samples = len(observed.x) + max(len(ref.x) for ref in references)
        results = map_calculations(compare, candidates, block_size=8, memory_bytes=(1 << 20) + samples * 128)
        # Publish extracted bands only on the owner after every comparison succeeded.
        checkpoint()
        for result in results:
            card = result.candidate
            if (result.aligned_reference is not None and card.band_set is None
                    and card.reference is not None and card.reference.band_set is None):
                card.band_set = card.reference.band_set = result.aligned_reference.band_set
    return sorted(results, key=lambda result: result.score.combined, reverse=True)
