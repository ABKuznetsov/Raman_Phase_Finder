"""Bounded, project-local storage of Raman map reductions in Scientific Core."""

from __future__ import annotations

from collections import OrderedDict
import os
from pathlib import Path
from threading import Lock
from weakref import finalize

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.core.scientific_core_runtime import require_scientific_core


_BLOCK = 1 << 20


def _signature(data):
    source = data.source
    stat = source.stat() if isinstance(source, Path) else os.fstat(source.file.fileno())
    return data.revision, data.plane, stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _release(entries):
    while entries:
        _, (resolver, _) = entries.popitem()
        resolver.close()


class MapResults:
    """Keep sealed float64 images and ROI means, never the cube or a database handle."""

    def __init__(self, capacity=64 << 20, limit=128):
        self.capacity = capacity
        self.limit = limit
        self._entries = OrderedDict()
        self._lock = Lock()
        self._memory = None
        self._size = 0
        finalize(self, _release, self._entries)

    def read(self, data, request, shape, compute):
        checkpoint()
        signature = _signature(data)
        key = signature, request
        with self._lock:
            if key in self._entries:
                self._entries.move_to_end(key)
                _, values = self._entries[key]
                payload = values.read((slice(None),) * len(shape)).payload
                checkpoint()
                return payload
        # Scans can take seconds. Do not hold a cache lock over SQLite or scratch I/O.
        payload = compute()
        checkpoint()
        if signature != _signature(data):
            raise ValueError("The project changed. Reopen Raman maps.")
        if 0 < len(payload) <= self.capacity and self.limit > 0:
            with self._lock:
                if key not in self._entries:
                    self._publish(key, shape, payload)
        return payload

    def _publish(self, key, shape, payload):
        require_scientific_core()
        from scientific_core.data import ArrayDescriptor
        from scientific_core.transport.chunks import SealedChunkResolver
        from scientific_core.transport.memory import MemoryBudget

        if self._memory is None:
            # Include temporary buffers for sealing and reading an immutable copy.
            self._memory = MemoryBudget(3 * self.capacity + 4 * _BLOCK)
        while self._size + len(payload) > self.capacity or len(self._entries) >= self.limit:
            _, (old, values) = self._entries.popitem(last=False)
            self._size -= values.descriptor.content.size
            old.close()
        resolver = SealedChunkResolver(self._memory, max_block=min(_BLOCK, self.capacity), max_total=self.capacity)
        try:
            manifest = resolver.write(payload[i:i+_BLOCK] for i in range(0, len(payload), _BLOCK))
            desc = ArrayDescriptor(manifest.logical, shape, "float64", 8)
            values = resolver.array(desc, max_output_bytes=self.capacity)
            checkpoint()
            self._entries[key] = resolver, values
            self._size += len(payload)
        except BaseException:
            resolver.close()
            raise
