"""One indexing pass for native RRUFF and ROD libraries, independent of sample axes."""
from hashlib import sha256
import sqlite3
import zipfile

from vibrational_finder.cancellation import JobCancelled, checkpoint
from vibrational_finder.core.models import SignalKind
from vibrational_finder.core.task_runtime import map_blocks
from vibrational_finder.models import ReferenceSpectrum


def profile_id(record, archive, stamps):
    if archive not in stamps:
        stat = archive.stat()
        stamps[archive] = (archive, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    return sha256(repr((stamps[archive], record.key, record.metadata.get("member"))).encode()).digest()


def indexed_profiles(source, records, identities):
    """Yield verified native coordinates in bounded blocks, including for read-only clients."""
    try:
        import numpy as np
    except ImportError:
        return
    try:
        for start in range(0, len(records), 200):
            checkpoint()
            ids = [r.key for r in records[start:start+200]]
            for key, stamp, digest, data in source.reference_cache.profile_rows(ids):
                if (stamp == identities[key] and isinstance(data, bytes) and data and len(data) % 16 == 0
                        and sha256(stamp + data).digest() == digest):
                    yield key, np.frombuffer(data, dtype="<f8").reshape(2, -1)
    except (sqlite3.Error, OSError):
        # Old and temporarily busy indexes still have the original ZIP reader.
        return


class IndexedLibrary:
    """Native archive adapters provide member decoding and trusted archive resolution."""

    def build_band_index(self, *, kind=None):
        self._require_writable_cache()
        return _build(self, self.reference_cache, self._records, kind, profiles_only=False)

    def indexed_band_count(self):
        return self.reference_cache.indexed_band_reference_count(self.name, self.band_recipe_version)

    def clear_band_index(self):
        self._require_writable_cache()
        self.reference_cache.clear_band_index(self.name)
        self.reference_cache.compact()

    def load_profile_arrays(self, records):
        return self._profiles(records, None)

    def load_unindexed_profiles(self, records):
        # Empty band mapping selects the same list decoder as load_spectrum.
        # The caller already checked the band cache for this entire batch.
        return self._profiles(records, {})

    def _profiles(self, records, bands):
        by_archive = {}
        for record in records:
            if record.source == self.name:
                path = self.profile_archive(record)
                if path is not None:
                    by_archive.setdefault(path, []).append(record)
        loaded = {}
        for path, group in by_archive.items():
            try:
                archive = zipfile.ZipFile(path)
            except (OSError, zipfile.BadZipFile):
                continue
            with archive:
                for record in group:
                    checkpoint()
                    try:
                        member, x, y = self._decode_member(archive, record, arrays=bands is None)
                    except (KeyError, ValueError, OSError, RuntimeError, EOFError, zipfile.BadZipFile):
                        continue
                    loaded[record.key] = ReferenceSpectrum(
                        x=x, y=y, kind=record.kind, name=record.name, record=record,
                        source_path=f"{path}:{member}", band_set=bands.get(record.key) if bands else None)
        return loaded

    def load_shortlist_profiles(self, records):
        return _shortlist(self, records)


def backfill_installed():
    """Only update existing desktop indexes. Never refresh or replace the catalogue."""
    from vibrational_finder.core.cache import app_cache_dir
    from vibrational_finder.core.data_sources import SourceQuery
    from .reference_cache import ReferenceSpectrumCache
    from .rod_source import RodSource
    from .rruff_source import RruffSource

    for adapter in (RodSource, RruffSource):
        root = app_cache_dir(create=False) / adapter.name.lower()
        reader = adapter(root, read_only=True)
        index = reader.reference_cache.index_path
        if not index.is_file() or index.is_symlink() or root.is_symlink():
            continue
        try:
            if not reader.reference_cache.needs_profiles(adapter.name, adapter.band_recipe_version):
                continue
            records = reader.reference_cache.search(SourceQuery(kind=SignalKind.RAMAN),
                                                    sources=[adapter.name], limit=-1)
            cache = ReferenceSpectrumCache(root, native=True)
            _build(reader, cache, records, SignalKind.RAMAN, profiles_only=True)
            cache.compact()
        except (OSError, sqlite3.Error):
            # An unavailable or locked library can be retried on the next launch.
            continue


def _extractor(name):
    from vibrational_finder.band_detection import BandDetectionOptions, extract_reference_band_set
    from vibrational_finder.preprocessing import PreprocessingOptions, preprocess_spectrum

    preprocessing = PreprocessingOptions(baseline_method="arpls", smoothing_window=7,
                                         smoothing_method="savgol", despike=True, normalize="max")
    detection = BandDetectionOptions(min_prominence=.04, min_distance_cm1=8., max_bands=80,
                                     backend="auto", fit_peaks=False)

    def extract(reference):
        try:
            processed = preprocess_spectrum(reference, preprocessing)
            origin = (reference.record.metadata.get("determination_method") if name == "ROD" else None)
            bands = extract_reference_band_set(processed, detection, origin=str(origin or "experimental"))
            if bands.bands:
                bands.processing_recipe.update(baseline_method="arpls", smoothing_method="savgol",
                                               smoothing_window=7, despike=True, normalization="max")
                return reference.record.key, bands
        except JobCancelled:
            raise
        except Exception:
            pass
        return None

    return extract


def _build(source, cache, catalog, kind, *, profiles_only):
    recipe = source.band_recipe_version
    indexed = cache.indexed_band_keys(source.name, recipe)
    available = cache.profile_stamps()
    stamps, identities, todo = {}, {}, []
    for record in catalog:
        checkpoint()
        if kind is not None and record.kind != kind:
            continue
        if profiles_only and record.key not in indexed:
            continue
        archive = source.profile_archive(record)
        if archive is None:
            continue
        identity = profile_id(record, archive, stamps)
        if record.key not in indexed or available.get(record.key) != identity:
            identities[record.key] = identity
            todo.append(record)
    if not todo:
        return 0, 0

    from .source_packages import progress
    report = progress.get()
    extract = _extractor(source.name) if not profiles_only else None

    def process(start):
        import numpy as np
        records = todo[start:start+200]
        rows, new = [], []
        if profiles_only:
            # Upgrade a verified legacy row directly, without reopening the ZIP.
            restored = dict(indexed_profiles(source, records, identities))
            for key, points in restored.items():
                data = points.tobytes()
                stamp = identities[key]
                rows.append((key, stamp, sha256(stamp + data).digest(), data))
            records = [r for r in records if r.key not in restored]
        traces = source.load_profile_arrays(records) if records else {}
        for record in records:
            checkpoint()
            trace = traces.get(record.key)
            if trace is None:
                continue
            key = record.key
            if key not in indexed:
                new.append(trace)
            # Store the original data before preprocessing. G4 resamples these
            # coordinates directly, never a smoothed or twice-interpolated trace.
            data = np.asarray((trace.x, trace.y), dtype="<f8").tobytes()
            stamp = identities[key]
            rows.append((key, stamp, sha256(stamp + data).digest(), data))
        bands = []
        for trace in new:
            checkpoint()
            if result := extract(trace):
                bands.append(result)
        checkpoint()
        if profiles_only:
            cache.backfill_profiles(rows, recipe)
        else:
            cache.upsert_band_sets(bands, recipe, profiles=rows)
        if report:
            report("index", min(start + 200, len(todo)), len(todo))
        return len(bands), len(records) - len(traces) + len(new) - len(bands)

    # When Core is still sampling load, make progress locally and ask again
    # after each committed batch. Never repeat a completed batch on fallback.
    counts = []
    start = 0
    if not profiles_only and len(todo) >= 800 and indexed.isdisjoint(identities):
        from .index_worker import parallel_index
        while len(todo) - start >= 800:
            def notify(stage, done, total):
                if report:
                    report(stage, start + done, len(todo))

            result = parallel_index(source, todo[start:], identities, notify)
            if result is None:
                break
            if result:
                counts.append(result)
                start += sum(result)
                continue
            counts.extend(map_blocks(process, [start], memory_bytes=96 << 20))
            start += 200
    if start < len(todo):
        counts.extend(map_blocks(process, range(start, len(todo), 200), memory_bytes=96 << 20))
    return sum(a for a, _ in counts), sum(b for _, b in counts)


def _shortlist(source, records):
    """Reuse the native profile for Match refinement, keeping public list semantics."""
    cache = source.reference_cache
    bands = cache.load_band_sets([r.key for r in records], source.band_recipe_version)
    paths, stamps, identities, loaded = {}, {}, {}, {}
    for record in records:
        archive = source.profile_archive(record) if record.source == source.name else None
        if archive is not None:
            paths[record.key] = archive
            identities[record.key] = profile_id(record, archive, stamps)
    candidates = {r.key: r for r in records if r.key in identities}
    for key, (x, y) in indexed_profiles(source, list(candidates.values()), identities):
        record = candidates[key]
        loaded[key] = ReferenceSpectrum(
            x=x.tolist(), y=y.tolist(), kind=record.kind, name=record.name, record=record,
            source_path=f"{paths[key]}:{record.metadata.get('member', '')}", band_set=bands.get(key))
    missing = [r for r in records if r.key not in loaded]
    if missing:
        loaded.update(source._profiles(missing, bands))
    return loaded
