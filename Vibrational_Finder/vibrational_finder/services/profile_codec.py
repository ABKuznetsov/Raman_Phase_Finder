"""Lossless native profile storage. The digest covers the original float64 bytes."""
from hashlib import sha256
import zlib

import numpy as np


def encode(values, *, axis):
    raw = values.tobytes()
    # Fixed point is optional, including for negative zero and non-finite data.
    if len(values) and np.isfinite(values).all():
        for digits in ((3, 4, 5, 6, 9, 10) if axis else range(15)):
            scale = 10 ** digits
            if np.max(np.abs(values)) >= 2**53 / scale:
                break
            scaled = np.rint(values * scale)
            if (scaled / scale).tobytes() != raw:
                continue
            integers = scaled.astype("<i8")
            if axis:
                integers = np.diff(integers, prepend=np.int64(0))
            peak = np.max(np.abs(integers))
            width = 2 if peak < 32768 else 4 if peak < 2**31 else 8
            payload = integers.astype(f"<i{width}", copy=False).tobytes()
            if axis:
                payload = zlib.compress(payload, 1)
            if len(payload) < len(raw):
                return bytes((digits, width)) + payload
            break
    return b"\0\0" + raw


def decode(blob, *, axis=False, count=None):
    if not isinstance(blob, bytes) or len(blob) <= 2:
        raise ValueError("Invalid profile")
    digits, width = blob[:2]
    payload = memoryview(blob)[2:]
    if width == 0 and digits == 0:
        values = np.frombuffer(payload, "<f8")
    else:
        if width not in (2, 4, 8) or digits > 14:
            raise ValueError("Invalid numeric format")
        if axis:
            decoder = zlib.decompressobj()
            payload = decoder.decompress(payload, count * width + 1)
            if not decoder.eof or decoder.unused_data or len(payload) != count * width:
                raise ValueError("Invalid coordinate grid")
        integers = np.frombuffer(payload, f"<i{width}")
        if axis:
            integers = np.cumsum(integers, dtype="<i8")
        values = integers.astype("<f8") / (10 ** digits)
    if count is not None and len(values) != count:
        raise ValueError("Inconsistent profile length")
    return values


def packed_rows(rows):
    for key, stamp, digest, data in rows:
        x, y = np.frombuffer(data, "<f8").reshape(2, -1)
        yield key, stamp, digest, encode(y, axis=False), sha256(x.tobytes()).digest(), encode(x, axis=True)


def restore(rows):
    axes = {}
    for key, stamp, digest, y_blob, axis_id, x_blob in rows:
        try:
            if axis_id is None:  # Previous float64 format during an upgrade.
                yield key, stamp, digest, y_blob
                continue
            y = decode(y_blob)
            if axis_id not in axes:
                axes[axis_id] = decode(x_blob, axis=True, count=len(y)).tobytes()
            x = axes[axis_id]
            if len(x) == y.nbytes:
                yield key, stamp, digest, x + y.tobytes()
        except (ValueError, TypeError, zlib.error):
            continue  # The archive reader handles damaged cache entries.
