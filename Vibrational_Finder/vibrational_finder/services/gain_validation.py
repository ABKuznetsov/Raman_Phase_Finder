"""Joint profile evidence for Raman Gain. The residual 3σ gate runs upstream."""
from __future__ import annotations

from math import isfinite, log1p

import numpy as np
from scipy.interpolate import BSpline
from scipy.ndimage import gaussian_filter1d, median_filter, percentile_filter
from scipy.optimize import nnls
from scipy.signal import find_peaks

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.plugin_api.search import GainFeatures
from vibrational_finder.services.phase_deconvolution import curvature_noise
from vibrational_finder.services.elastic_gain import ProfilePool, interpolate
from vibrational_finder.services.mixture_fit import _ordered


def _bands(x, y):
    step = x[1] - x[0]
    z = (y - y.min()) / max(np.ptp(y), 1e-14)
    background = gaussian_filter1d(percentile_filter(
        gaussian_filter1d(z, 2 / step), percentile=12, size=2 * int(50 / step) + 1), 16 / step)
    diff = np.diff(z, 2) / np.sqrt(6)
    sections = np.array_split(diff, max(1, len(x) // 75))
    noise = [1.4826 * np.median(abs(a - np.median(a))) for a in sections]
    sigma = np.maximum(.0001, np.interp(x, np.linspace(x[0], x[-1], len(noise)), noise))
    peaks, props = find_peaks(gaussian_filter1d(z - background, 1.), prominence=3 * sigma,
                              width=1.5, distance=3)
    return list(zip(x[peaks], props["prominences"])), sigma * np.ptp(y)


def _projection(x, count):
    knots = np.r_[[x[0]] * 3, np.linspace(x[0], x[-1], count), [x[-1]] * 3]
    return np.linalg.qr(BSpline.design_matrix(x, knots, 3).toarray())[0]


class _Joint:
    def __init__(self, x, y, fixed, count):
        self.q = _projection(x, count)
        self.y = self.project(y)
        self.fixed = np.column_stack([self.project(a) for a in fixed])
        self.residual = self.subtract(self.y)

    def subtract(self, projected):
        return projected - self.fixed @ nnls(self.fixed, projected)[0]

    def project(self, a):
        return a - self.q @ (self.q.T @ a)

    def fit(self, a):
        design = np.column_stack((self.fixed, self.project(a)))
        weights = nnls(design, self.y)[0]
        return self.y - design @ weights, weights[-1]


def q6(features):
    def unit(v):
        return min(1., max(0., v))
    return round(log1p(100 * max(0., features.partial)) + .25 * (
        unit(features.local) + features.coverage + unit((features.effective_bands - 1) / 3)
        - features.absent), 11)


_CUSTOM_GAIN = {"search.retriever", "search.fitter", "search.validator", "search.ranker"}


class GainTrial:
    def __init__(self, observed, options, stages):
        self.observed, self.options, self.stages = observed, options, stages
        self.extra = set()
        self.retry_without_median = bool(options.gain_median and len(options.accepted_profiles) == 1
                                         and not stages.keys() & _CUSTOM_GAIN)
        self.pool = None
        self.full = None
        points = _ordered(observed)
        window = options.matching_options.gain_window
        if points is None:
            return
        u, v = points
        lo, hi = u[0], u[-1]
        if window and window.measured:
            lo, hi = max(lo, window.measured[0]), min(hi, window.measured[1])
        if hi - lo < 60:
            return
        self.x = x = np.linspace(lo, hi, min(4096, round((hi-lo) / 2) + 1))
        y = np.interp(x, u, v)
        fixed = [interpolate(ref, x) for ref in options.accepted_profiles]
        if any(a is None or np.ptp(a) == 0 for a in fixed):
            return
        if len(fixed) == 1:
            self.pool = ProfilePool(x, y, fixed[0], stages.get("search.retriever"))
        self.centers = []
        for ref, a in zip(options.accepted_profiles, fixed):
            bands = getattr(ref, "band_set", None)
            self.centers.extend([b.position for b in bands.bands] if bands else [c for c, _ in _bands(x, a)[0]])
        self.full = _Joint(x, y, fixed, 5 if np.ptp(x) <= 950 else 11)
        use = (x >= 300) & (x <= 1250)
        self.use = use if use.sum() >= 30 else np.ones(len(x), bool)
        self.short = _Joint(x[self.use], y[self.use], [a[self.use] for a in fixed], 5)
        self.peaks = _bands(x, self.full.residual)[0]
        self.sigma = _bands(x, y)[1]

    def _confirmed_positions(self):
        """A6 on the signed residual, independent of the candidate being tested."""
        x, y = self.x, self.pool.y
        sigma = max(1e-14, curvature_noise(y))
        residual = self.full.residual
        if self.options.gain_median:
            residual = self.full.subtract(self.full.project(median_filter(y, size=3)))
        window = self.options.matching_options.gain_window
        for width in (2.5, 4., 6., 8., 12.):
            checkpoint()
            half = int(np.ceil(1.75 * width))
            if len(x) <= 2 * half:
                continue
            u = np.arange(-half, half + 1)
            template = np.exp(-4 * np.log(2) * (u / width)**2)
            template -= template.mean()
            template /= np.linalg.norm(template)
            response = np.correlate(residual, template, "same")
            radius = width * (x[1] - x[0]) / 2
            for i in find_peaks(response, height=3 * sigma)[0]:
                if i < half or i + half >= len(x):
                    continue
                c = x[i]
                if (window and not window.includes(c)) or not self.distinct(c):
                    continue
                if any(abs(c - center) < radius for center in self.centers):
                    continue
                area = residual[i-half:i+half+1]
                # One spike must not carry the whole matched-filter response.
                if np.max(template * (area - np.median(area))) <= .75 * response[i]:
                    yield c

    def distinct(self, c):
        return all(abs(c - v) > 10 for v in self.centers)

    def features(self, row):
        if "search.fitter" in self.stages:
            return self.stages["search.fitter"](self.observed, self.options, row)
        if self.full is None:
            return None
        a = interpolate(row.candidate.reference, self.x)
        if a is None or not np.ptp(a):
            return None
        residual, amplitude = self.full.fit(a)
        original = self.full.residual
        gain = original**2 - residual**2
        mask = np.zeros(len(a), bool)
        contributions = []
        last = -np.inf
        for c in sorted(b.position for b in row.reference_bands):
            if c - last >= 20 and self.distinct(c):
                zone = abs(self.x - c) <= 8
                mask |= zone
                last = c
                contributions.append(max(0., gain[zone].sum()))
        local = gain[mask].sum() / max(1e-14, original[mask] @ original[mask])
        effective = sum(contributions)**2 / max(1e-30, sum(d*d for d in contributions))
        trial, _ = self.short.fit(a[self.use])
        base = self.short.residual
        partial = 1 - (trial @ trial) / max(1e-18, base @ base)
        selected, used = [], set()
        detectable = absent = 0
        peaks = sorted(_bands(self.x, a)[0], key=lambda p: -p[1])
        for c, height in peaks:
            if not self.distinct(c) or any(abs(c-v) < 20 for v in selected):
                continue
            selected.append(c)
            visible = height >= .4 * peaks[0][1] and amplitude * height * np.ptp(a) > 3 * np.interp(c, self.x, self.sigma)
            detectable += int(visible)
            nearest = min(((abs(p-c), i) for i, (p, _) in enumerate(self.peaks)
                           if i not in used), default=None)
            if nearest and nearest[0] <= 10:
                used.add(nearest[1])
            else:
                absent += int(visible)
        return GainFeatures(partial, local, len(used) / max(1, len(selected)), effective, absent / max(1, detectable))

    def rank(self, matches, extra):
        ranked = []
        # After the binary trial, validate only the leading standard Gain proposal.
        if len(self.options.accepted_profiles) > 1 and not self.stages.keys() & {
                "search.fitter", "search.validator", "search.ranker"}:
            leading = self.features(matches[0])
            if leading is not None and leading.local <= .10:
                matches.clear()
            return
        g4 = (self.pool is not None and bool(self.pool.rows) and self.options.gain_median is not None
              and not self.stages.keys() & _CUSTOM_GAIN)
        positions = tuple(self._confirmed_positions()) if g4 else ()
        self.retry_without_median = bool(g4 and self.options.gain_median)
        for row in matches:
            checkpoint()
            f = self.features(row)
            if f is None:
                if g4:
                    row.score_terms += (("extended", 1.),)
                ranked.append((1, row.score.combined, row))
                continue
            if not self.stages.get("search.validator", lambda h: h.local > .10)(f):
                continue
            score = float(self.stages.get("search.ranker", q6)(f))
            if not isfinite(score):
                raise ValueError("Non-finite Gain score")
            tail = row.candidate.key in extra
            row.score_terms += (("q6", score), ("s3", float(f.local)))
            if g4:
                # The retry decision precedes the individual profile gate.
                if not tail:
                    self.retry_without_median = False
                share = self.pool.shares.get(row.candidate.key)
                tail = share is None
                if not tail:
                    if not any(abs(c - b.position) <= 6. for b in row.reference_bands for c in positions):
                        continue
                    score += .25 * share
                    row.score_terms += (("elastic_share", share), ("g4", score))
            row.score_terms += (("extended", float(tail)),)
            ranked.append((2 if tail else 0, score, row))
        ranked.sort(key=lambda item: (item[0], -item[1]))
        matches[:] = [row for _, _, row in ranked]
        for index, row in enumerate(matches):
            row.score_terms += (("gain_order", float(index)),)
