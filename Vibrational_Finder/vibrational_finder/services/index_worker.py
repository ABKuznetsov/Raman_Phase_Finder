"""Parallel preparation of built-in archives. Only the owner writes the shared index."""
from pathlib import Path
import json
import sys

_BATCH = 200
_WORKER_BYTES = 384 << 20


def _worker(request):
    from dataclasses import asdict
    from hashlib import sha256
    import numpy as np
    from vibrational_finder.core.models import CandidateRecord, SignalKind
    from vibrational_finder.services.library_index import _extractor
    from vibrational_finder.services.profile_codec import packed_rows
    from vibrational_finder.services.rod_source import RodSource
    from vibrational_finder.services.rruff_source import RruffSource

    name, root, batches = json.loads(request.read_text(encoding="utf8"))
    source = {"RRUFF": RruffSource, "ROD": RodSource}[name](root, read_only=True)
    extract = _extractor(name)
    for start, inputs in batches:
        records = [CandidateRecord(key, name, "", kind=SignalKind.RAMAN, metadata=metadata)
                   for key, metadata, stamp in inputs]
        traces = source.load_profile_arrays(records)
        path = request.parent / f"{start}.part"
        with path.open("wb") as stream:
            for key, _, stamp in inputs:
                trace = traces.pop(key, None)
                if trace is None:
                    stream.write(b"null\n")
                    continue
                raw = np.asarray((trace.x, trace.y), dtype="<f8").tobytes()
                digest = sha256(bytes.fromhex(stamp) + raw).digest()
                (_, _, _, y, axis, x), = packed_rows([(key, stamp, digest, raw)])
                result = extract(trace)
                header = [len(y), len(x), asdict(result[1]) if result else None]
                stream.write(json.dumps(header).encode() + b"\n")
                stream.write(digest + axis + y + x)
        path.replace(path.with_suffix(".ready"))


def _commit(path, source, batch, identities):
    from vibrational_finder.cancellation import checkpoint
    from vibrational_finder.models import ReferenceBandSet, SpectralBand
    from .library_index import profile_id

    rows, bands, stamps = [], [], {}
    with path.open("rb") as stream:
        for record in batch:
            checkpoint()
            header = json.loads(stream.readline())
            if header is None:
                continue
            ny, nx, data = header
            digest, axis = stream.read(32), stream.read(32)
            y, x = stream.read(ny), stream.read(nx)
            key = record.key
            stamp = identities[key]
            if (len(x) != nx or len(y) != ny or
                    profile_id(record, source.profile_archive(record), stamps) != stamp):
                raise ValueError("Reference archive changed during indexing")
            rows.append((key, stamp, digest, y, axis, x))
            if data:
                data["bands"] = [SpectralBand(**b) for b in data["bands"]]
                bands.append((key, ReferenceBandSet(**data)))
    source.reference_cache.commit_index_batch(bands, source.band_recipe_version, rows)
    return len(bands)


def parallel_index(source, records, identities, report):
    from tempfile import TemporaryDirectory
    from vibrational_finder.cancellation import JobCancelled, checkpoint
    from vibrational_finder.core.models import SignalKind
    from vibrational_finder.core.task_runtime import (
        calculation_slots, map_calculations, resource_host, run_core_task, run_python_worker,
    )

    if (getattr(sys, "frozen", False) or source.name not in ("RRUFF", "ROD")
            or any(r.kind != SignalKind.RAMAN for r in records)):
        return None
    if resource_host().limits.slots < 2:
        return None
    workers = min(8, calculation_slots(_WORKER_BYTES, external=True), (len(records) + 399) // 400)
    if workers < 2:
        return ()
    # Replan long jobs as the machine recovers or other applications start.
    records = records[:workers * 1400]
    indexed = done = 0

    def prepare(i):
        from scientific_core.runtime.context import current_execution
        request = folder / f"{i}.json"
        batches = [(start, [(r.key, r.metadata, identities[r.key].hex()) for r in records[start:start+_BATCH]])
                   for start in range(i*_BATCH, len(records), workers*_BATCH)]
        request.write_text(json.dumps((source.name, str(source.cache_root.absolute()), batches)), encoding="utf8")
        run_python_worker(current_execution(), ["-IB", str(Path(__file__).resolve()), str(request)])
        return True

    def collect():
        nonlocal done, indexed
        for path in sorted(folder.glob("*.ready")):
            start = int(path.stem)
            batch = records[start:start+_BATCH]
            indexed += _commit(path, source, batch, identities)
            done += len(batch)
            path.unlink()
            if report:
                report("index", done, len(records))

    with TemporaryDirectory() as temporary:
        folder = Path(temporary)
        try:
            completed = run_core_task(lambda: map_calculations(
                prepare, list(range(workers)), block_size=1, memory_bytes=_WORKER_BYTES,
                external=True, on_poll=collect))
        except JobCancelled:
            raise
        except Exception:
            checkpoint()
            if done:
                raise
            # A restricted runtime may not expose an independent Python executable.
            return None
        if not completed:
            # Core may grant only one slot during startup or under other load.
            return ()
        collect()
    if done != len(records):
        raise RuntimeError("Incomplete reference index")
    return indexed, done - indexed


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    _worker(Path(sys.argv[1]))
