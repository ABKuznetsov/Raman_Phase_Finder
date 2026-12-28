"""Positive Elastic Net retrieval without a training step or a full Gram matrix."""
from __future__ import annotations

from collections import OrderedDict
from functools import cache
from itertools import groupby, islice
from threading import Lock
from hashlib import sha256

import numpy as np
from scipy.ndimage import gaussian_filter1d
from scipy.optimize import nnls

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.core.axis_units import require_shift
from vibrational_finder.services.mixture_fit import _ordered
from vibrational_finder.services.profile_cache import read_profiles, save_profiles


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
    from .rruff_block import resample
    return resample(points, x)


@cache
def _filter_cache():
    """Only derived library blocks, with eviction under the shared b7 memory budget."""
    import atexit
    from vibrational_finder.core.task_runtime import resource_host
    host = resource_host()
    from scientific_core.sdk import Application
    app = Application()
    group = app.resources(host)
    atexit.register(app.close)
    return group.prepared_cache(min(64 << 20, group.limits.memory_bytes),
                                authorize=lambda key: key.access == "native-library")


def _filter_block(block, step):
    store = _filter_cache()
    from scientific_core.resources import PreparedKey, ResourceBusy
    key = PreparedKey(sha256(block).hexdigest(), "v1", "highpass", "v1",
                      sha256(repr((block.shape, float(step))).encode()).hexdigest(),
                      "scipy", "float64", "native-library")
    try:
        with store.acquire(key, block.nbytes, lambda: highpass(block, step).tobytes()) as data:
            block[:] = np.frombuffer(data, dtype=np.float64).reshape(block.shape)
    except ResourceBusy:
        block[:] = highpass(block, step)


def _resampled(rows, axis):
    """Check each shared grid once. Keep NumPy's platform-specific rounding."""
    from vibrational_finder.models import ReferenceSpectrum
    coverage = .5 * np.ptp(axis)
    for grid, group in groupby(rows, key=lambda row: row[1][0].tobytes()):
        u = np.frombuffer(grid, dtype="<f8")
        regular = len(u) >= 15 and np.isfinite(u).all() and np.all(np.diff(u) > 0)
        covered = min(u[-1], axis[-1]) - max(u[0], axis[0]) >= coverage
        for key, (x, y) in group:
            checkpoint()
            if regular:
                yield key, np.interp(axis, u, y, left=0., right=0.) if covered and np.isfinite(y).all() else None
            else:
                yield key, interpolate(ReferenceSpectrum(x, y), axis)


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
        from .library_index import IndexedLibrary
        native = len(a) >= 256 and all(isinstance(row[0], IndexedLibrary) for row in self.rows.values())
        for start in range(0, len(a), 256):
            checkpoint()
            block = a[start:start+256]
            if native:
                _filter_block(block, step)
            else:
                block[:] = highpass(block, step)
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
    from .library_index import IndexedLibrary, indexed_profiles, profile_id
    identities = {}
    axis = sha256(pool.x.astype("<f8", copy=False).tobytes()).digest()
    stamps = {}
    pending = {}
    cached = {}
    for _, record, bands, ref in rows:
        checkpoint()
        if ref is not None:
            pool.add(source, record, bands, ref)
            continue
        archive = source.profile_archive(record)
        if archive is None:
            continue
        identity = identities[record.key] = profile_id(record, archive, stamps)
        key = sha256(identity + axis).digest()
        with _cache_lock:
            values = _cache.get(key)
            if values is not None:
                _cache.move_to_end(key)
        if values is not None:
            cached[key] = values
        pending[record.key] = (record, bands, key)
    if not pending:
        return
    loader = getattr(source, "load_profile_arrays", source.load_shortlist_profiles)
    # Keep catalogue order even when only some rows are cached.
    keys = [key for _, _, key in pending.values() if key not in cached]
    for start in range(0, len(keys), 400):
        cached.update(read_profiles(keys[start:start+400], len(pool.x)))
    missing = [r for r, _, key in pending.values() if key not in cached]
    prepared = {}
    if missing and isinstance(source, IndexedLibrary):
        profiles = indexed_profiles(source, missing, identities)
        for key, values in _resampled(profiles, pool.x):
            prepared[key] = values
            if len(prepared) * pool.x.nbytes > 96 << 20:
                raise ArithmeticError("Elastic Net profile budget exceeded")
        missing = [r for r in missing if r.key not in prepared]
    if len(missing) >= 1600 and len(missing) * pool.x.nbytes <= 96 << 20:
        from .rruff_source import RruffSource
        if type(source) is RruffSource:
            prepared.update(_prepare_blocks(missing, source, pool.x))
    missing = [r for r in missing if r.key not in prepared]
    loaded = {}
    unread = iter(missing)
    batch_keys = set()
    updates = []
    for record, bands, key in pending.values():
        checkpoint()
        if key in cached:
            values = cached[key]
        else:
            if record.key in prepared:
                values = prepared.pop(record.key)
            else:
                if record.key not in batch_keys:
                    batch = list(islice(unread, 400))
                    batch_keys = {r.key for r in batch}
                    loaded = dict(loader(batch))
                if record.key not in loaded:
                    continue
                values = interpolate(loaded.pop(record.key), pool.x)
            updates.append((key, values.astype("<f8", copy=False).tobytes() if values is not None else b""))
        if values is None:
            continue
        pool.store(source, record, bands, values)
        with _cache_lock:
            if key not in _cache:
                _cache[key] = values
                _cache_bytes += values.nbytes
                while _cache_bytes > 96 << 20:
                    _cache_bytes -= _cache.popitem(last=False)[1].nbytes
        if len(updates) >= 400:
            save_profiles(updates)
            updates.clear()
    save_profiles(updates)


def _prepare_blocks(records, source, x):
    """Core schedules independent ZIP readers. Only the owner commits the cache."""
    import json
    import sys
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from vibrational_finder.cancellation import JobCancelled
    from vibrational_finder.core.task_runtime import map_calculations, run_core_task, run_python_worker
    if getattr(sys, "frozen", False):
        return {}
    worker = Path(__file__).with_name("rruff_block.py")
    rows = []
    for record in records:
        checkpoint()
        rows.append((str(source.profile_archive(record)), record.metadata.get("member")))
    size = min(1600, (16 << 20) // x.nbytes)
    starts = list(range(0, len(rows), size))

    def read(start):
        from scientific_core.runtime.context import current_execution
        with TemporaryDirectory() as folder:
            request, output = Path(folder)/"input.json", Path(folder)/"out.npy"
            request.write_text(json.dumps((x.tolist(), rows[start:start+size])), encoding="utf8")
            run_python_worker(current_execution(), ["-IB", str(worker), str(request), str(output)])
            return np.load(output, allow_pickle=False)

    try:
        blocks = run_core_task(lambda: map_calculations(
            read, starts, block_size=1, memory_bytes=96 << 20, external=True))
    except JobCancelled:
        raise
    except Exception:
        # Embedded runtimes may not expose an independent Python executable.
        checkpoint()
        return {}
    return {records[start+i].key: row.copy() for start, block in zip(starts, blocks)
            for i, row in enumerate(block) if np.isfinite(row).all()}
