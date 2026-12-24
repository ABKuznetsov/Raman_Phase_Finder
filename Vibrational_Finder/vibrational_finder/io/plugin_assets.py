"""Opaque plugin content in the same immutable object store as the RPFF sections."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryFile
from threading import Lock
from weakref import finalize

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.plugin_api.project_storage import BLOCK_BYTES, ProjectAsset

_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,119}")
_NAME = re.compile(r"[\w][\w .+-]{0,199}")
_DIGEST = re.compile("[0-9a-f]{64}")
MAX_ENTRIES = 4096
MAX_INDEX = 32 << 20
MAX_BYTES = 256 << 30


def _text(value, pattern):
    return type(value) is str and bool(pattern.fullmatch(value))


def _validate(info, keys):
    if (not _text(info.plugin_id, _ID) or not _text(info.format_id, _ID)
            or not _text(info.name, _NAME) or type(info.schema_version) is not int
            or not 1 <= info.schema_version <= 2147483647
            or type(info.plugin_version) is not str or not 1 <= len(info.plugin_version) <= 120
            or type(info.size) is not int or not 0 <= info.size <= MAX_BYTES
            or not _text(info.sha256, _DIGEST)
            or len(keys) != (info.size + BLOCK_BYTES - 1) // BLOCK_BYTES
            or not all(_text(k, _DIGEST) for k in keys)
            or type(info.metadata_json) is not str or len(info.metadata_json.encode()) > 65536
            or type(info.metadata) is not dict):
        raise ValueError("Invalid plugin data descriptor.")
    json.dumps(info.metadata, allow_nan=False)


class _Spool:
    """Private immutable backing independent of the plugin's original files."""
    def __init__(self):
        self.file = TemporaryFile()
        finalize(self, self.file.close)
        self.lock = Lock()

    def read(self, index, size):
        with self.lock:
            self.file.seek(index * BLOCK_BYTES)
            return self.file.read(size)


@dataclass(frozen=True, slots=True)
class StoredAsset:
    info: ProjectAsset
    keys: tuple[str, ...]
    source: Path | _Spool = field(repr=False, compare=False)

    def __deepcopy__(self, memo):
        return self

    @property
    def identity(self):
        return self.info.plugin_id, self.info.name

    @contextmanager
    def _reader(self):
        if isinstance(self.source, Path):
            from .project_sqlite import reader_at, _read_object
            with reader_at(self.source) as reader:
                if reader.tx is None:
                    yield lambda i, n: reader.payload(self.keys[i], n)
                else:
                    yield lambda i, n: _read_object(reader.tx, self.keys[i], n)
        else:
            yield self.source.read

    def _block(self, read, i):
        checkpoint()
        size = min(BLOCK_BYTES, self.info.size - i * BLOCK_BYTES)
        raw = read(i, size)
        if len(raw) != size or sha256(raw).hexdigest() != self.keys[i]:
            raise ValueError("Damaged plugin data block.")
        return raw

    def read(self, offset, size):
        if (type(offset) is not int or type(size) is not int or offset < 0
                or not 0 <= size <= BLOCK_BYTES or offset + size > self.info.size):
            raise ValueError("Invalid plugin data range.")
        if not size:
            return b""
        first, skip = divmod(offset, BLOCK_BYTES)
        with self._reader() as read:
            raw = self._block(read, first)
            if skip + size > len(raw):
                raw += self._block(read, first + 1)
            return raw[skip:skip+size]

    def copy_to(self, writer):
        if self.source == writer.existing:
            return
        digest = sha256()
        with self._reader() as read:
            for i in range(len(self.keys)):
                raw = self._block(read, i)
                digest.update(raw)
                writer.put(raw)
        if digest.hexdigest() != self.info.sha256:
            raise ValueError("Damaged plugin data stream.")


def stage(owner, version, name, blocks, *, format_id, schema_version, metadata=None):
    if metadata is not None and type(metadata) is not dict:
        raise ValueError("Expected a JSON metadata object.")
    meta = json.dumps(metadata or {}, sort_keys=True, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
    info = ProjectAsset(owner, name, format_id, schema_version, version, meta, 0, sha256().hexdigest())
    _validate(info, ())
    spool = _Spool()
    size, keys, digest = 0, [], sha256()
    buf = bytearray()
    for part in blocks:
        checkpoint()
        if type(part) is not bytes or size + len(part) > MAX_BYTES:
            raise ValueError("Invalid plugin byte stream.")
        size += len(part)
        rest = memoryview(part)
        while rest:
            checkpoint()
            n = min(len(rest), BLOCK_BYTES - len(buf))
            buf.extend(rest[:n])
            rest = rest[n:]
            if len(buf) == BLOCK_BYTES:
                spool.file.write(buf)
                digest.update(buf)
                keys.append(sha256(buf).hexdigest())
                buf.clear()
    if buf:
        spool.file.write(buf)
        digest.update(buf)
        keys.append(sha256(buf).hexdigest())
    spool.file.flush()
    return StoredAsset(replace(info, size=size, sha256=digest.hexdigest()), tuple(keys), spool)


def index(assets):
    if (len(assets) > MAX_ENTRIES or len({a.identity for a in assets}) != len(assets)
            or sum(a.info.size for a in assets) > MAX_BYTES):
        raise ValueError("Invalid plugin data index or project storage limit exceeded.")
    rows = []
    for item in sorted(assets, key=lambda a: a.identity):
        _validate(item.info, item.keys)
        rows.append(dict(asdict(item.info), blocks=item.keys))
    raw = json.dumps(dict(version=1, entries=rows), sort_keys=True, ensure_ascii=False,
                     allow_nan=False, separators=(",", ":")).encode()
    if len(raw) > MAX_INDEX:
        raise ValueError("Plugin index too large.")
    return raw


def decode(raw, path):
    try:
        table = json.loads(raw)
        if (type(table) is not dict or set(table) != {"version", "entries"}
                or type(table["version"]) is not int or table["version"] != 1
                or type(table["entries"]) is not list or not 0 < len(table["entries"]) <= MAX_ENTRIES):
            raise ValueError("Unsupported plugin data index.")
        assets = []
        for row in table["entries"]:
            if type(row) is not dict or type(row.get("blocks")) is not list:
                raise ValueError("Invalid plugin data index.")
            keys = tuple(row.pop("blocks"))
            assets.append(StoredAsset(ProjectAsset(**row), keys, path))
        index(assets)
        return tuple(assets)
    except (TypeError, KeyError, RecursionError, OverflowError) as exc:
        raise ValueError("Invalid plugin data index.") from exc


def rebind(assets, path):
    return tuple(replace(a, source=path) for a in assets)
