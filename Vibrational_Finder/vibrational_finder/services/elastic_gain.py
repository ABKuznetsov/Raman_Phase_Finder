"""Positive Elastic Net retrieval without a training step or a full Gram matrix."""
from __future__ import annotations

from collections import OrderedDict
from threading import Lock

import numpy as np
from scipy.ndimage import gaussian_filter1d
from scipy.optimize import nnls

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.core.axis_units import require_shift
from vibrational_finder.services.mixture_fit import _ordered


def highpass(a, step):
    z = gaussian_filter1d(a, 1.5 / step) - gaussian_filter1d(a, 30 / step)
    return z / np.maximum(np.linalg.norm(z, axis=-1, keepdims=True), 1e-12)


def positive_net(a, y):
    """Solve 0.5 ||y-Aw||² + .02 Σw + .0025 ||w||² by active-set NNLS."""
    w = np.zeros(len(a))
    active = np.zeros(len(a), bool)
    residual = y
    for _ in range(128):
        checkpoint()
        gradient = a @ residual - .02
        gradient[active] = 0.
        if gradient.max(initial=0.) <= 1e-9:
            return w
        # Add the most violated coordinates. Refit all active columns together.
        indices = np.flatnonzero(gradient > 1e-9)
        active[indices[np.argsort(-gradient[indices], kind="stable")[:16]]] = True
        if active.sum() > 512:
            raise ArithmeticError("Elastic Net active set too large")
        sub = a[active]
        gram = sub @ sub.T + .005 * np.eye(len(sub))
        lower = np.linalg.cholesky(gram)
        w[active] = nnls(lower.T, np.linalg.solve(lower, sub @ y - .02))[0]
        residual = y - w[active] @ sub
    raise ArithmeticError("Elastic Net did not converge")


def _weights(a, y, fixed):
    # The accepted phase is unpenalized. If its optimum is negative, solve
    # the constrained boundary problem with its coefficient fixed at zero.
    weights = positive_net(a - np.outer(a @ fixed, fixed), y - (fixed @ y) * fixed)
    if fixed @ (y - weights @ a) < 0:
        weights = positive_net(a, y)
    return weights


def _top(weights):
    return [int(i) for i in np.argsort(-weights, kind="stable")[:10] if weights[i] > 0]


def retrieve(a, y, fixed):
    return _top(_weights(a, y, fixed))


def interpolate(trace, x):
    if trace is None:
        return None
    require_shift(trace.x_unit)
    points = _ordered(trace)
    if points is None:
        return None
    u, v = points
    if min(u[-1], x[-1]) - max(u[0], x[0]) < .5 * np.ptp(x):
        return None
    return np.interp(x, u, v, left=0., right=0.)


class ProfilePool:
    def __init__(self, x, y, fixed, provider):
        self.x, self.y, self.fixed = x, y, fixed
        self.provider = provider
        self.rows = {}
        self.shares = {}

    def add(self, source, record, bands, reference):
        values = interpolate(reference, self.x)
        if values is None:
            return
        self.store(source, record, bands, values)

    def store(self, source, record, bands, values):
        if (len(self.rows) + 1) * values.nbytes > 96 << 20:
            raise ArithmeticError("Elastic Net profile budget exceeded")
        self.rows[record.key] = source, record, bands, values

    def ordered(self):
        if not self.rows:
            return []
        if self.provider:
            profiles = {key: tuple(row[-1]) for key, row in self.rows.items()}
            keys = self.provider(tuple(self.x), tuple(self.y), tuple(self.fixed), profiles)
            if any(k not in self.rows for k in keys):
                raise ValueError("Retriever returned an unknown candidate")
            return list(dict.fromkeys(keys))[:10]
        step = self.x[1] - self.x[0]
        keys = list(self.rows)
        a = np.stack([row[-1] for row in self.rows.values()])
        for start in range(0, len(a), 256):
            checkpoint()
            a[start:start+256] = highpass(a[start:start+256], step)
        weights = _weights(a, highpass(self.y, step), highpass(self.fixed, step))
        ordered = _top(weights)
        # Normalize over the whole solution, not just the five automatic cards.
        total = weights.sum()
        self.shares = {keys[i]: float(weights[i] / total) for i in ordered[:5]}
        return [keys[i] for i in ordered]


# Cache only local, versioned library profiles. Never cache a sample or project.


_cache_lock = Lock()
_cache = OrderedDict()
_cache_bytes = 0


def archive_profiles(pool, source, rows):
    global _cache_bytes
    axis = (pool.x[0], pool.x[-1], len(pool.x))
    stamps = {}
    pending = {}
    for _, record, bands, ref in rows:
        checkpoint()
        if ref is not None:
            pool.add(source, record, bands, ref)
            continue
        archive = source.profile_archive(record)
        if archive is None:
            continue
        if archive not in stamps:
            stat = archive.stat()
            stamps[archive] = (archive, stat.st_ino, stat.st_size, stat.st_mtime_ns)
        key = (stamps[archive], record.key, record.metadata.get("member"), axis)
        with _cache_lock:
            values = _cache.get(key)
            if values is not None:
                _cache.move_to_end(key)
        if values is not None:
            pool.store(source, record, bands, values)
        else:
            pending[record.key] = (record, bands, key)
    if not pending:
        return
    loaded = source.load_shortlist_profiles([r for r, _, _ in pending.values()])
    for record, bands, key in pending.values():
        checkpoint()
        values = interpolate(loaded.get(record.key), pool.x)
        if values is None:
            continue
        pool.store(source, record, bands, values)
        with _cache_lock:
            if key not in _cache:
                _cache[key] = values
                _cache_bytes += values.nbytes
                while _cache_bytes > 96 << 20:
                    _cache_bytes -= _cache.popitem(last=False)[1].nbytes
