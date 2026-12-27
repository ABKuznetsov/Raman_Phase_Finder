"""Calibrated Raman maps and XY slices of spectral volumes. A block never spans rows or splits a spectrum."""
from __future__ import annotations

from array import array
from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from itertools import pairwise
import json
from math import isfinite, prod
from pathlib import Path
import re
import sys
import tempfile
from threading import Lock
from uuid import uuid4
from weakref import finalize

from vibrational_finder.cancellation import checkpoint, report_task_progress
from vibrational_finder.services.raman_map_roi import _FORMATS, _read_npy_header, iter_npy_blocks

MAX_BLOCK = 1 << 20
MAX_PIXELS = 2 ** 22
MAX_BLOCKS = 131072
MAX_MAP_BYTES = 8 << 30
MAX_MAPS = 128
_DIGEST = re.compile("[0-9a-f]{64}")
Box = tuple[int, int, int, int]  # x0, y0, x1, y1, exclusive right and bottom
Band = tuple[float, float]


def _check_data(shape, dtype):
    if (len(shape) != 3 or any(type(n) is not int or n < 1 for n in shape)
            or dtype not in ("f32", "f64")):
        raise ValueError("Invalid Raman map dimensions or data type.")
    rows, columns, channels = shape
    pixels = rows * columns
    width = _FORMATS[dtype][1] * channels
    step = min(32, MAX_BLOCK // width)
    if (not step or pixels > MAX_PIXELS or pixels * width > MAX_MAP_BYTES or
            rows * ((columns + step - 1) // step) > MAX_BLOCKS):
        raise ValueError("This Raman map exceeds the project limits.")
    return step


def inspect_map(path):
    try:
        with Path(path).open("rb") as stream:
            shape, dtype = _read_npy_header(stream, None)
    except ImportError as exc:
        raise ValueError("NumPy is needed to import NPY maps.") from exc
    _check_data((prod(shape[:-2]), *shape[-2:]), dtype)
    return shape, dtype


def _numbers(values):
    return all(type(v) in (float, int) and isfinite(v) for v in values)


def calibration(channels, start, step, dx="", dy="", axis_path=None):
    """Text calibration allows one Raman shift per line, including nonlinear grids."""
    def number(value):
        try:
            return float(str(value).strip().replace(",", "."))
        except ValueError as exc:
            raise ValueError("Enter numeric calibration values.") from exc

    if axis_path:
        with Path(axis_path).open(encoding="utf-8-sig") as src:
            text = src.read(8 * 1024**2 + 1)
        if len(text) > 8 * 1024**2:
            raise ValueError("Calibration file is too large.")
        axis = tuple(number(line) for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#"))
    else:
        first, delta = number(start), number(step)
        axis = tuple(first + i * delta for i in range(channels))
    pitch = (number(dx), number(dy)) if dx or dy else None
    _validate_axes(axis, channels, pitch)
    return axis, pitch


def _validate_axes(axis, count, pitch):
    if (len(axis) != count or not _numbers(axis)
            or not (all(x < y for x, y in pairwise(axis)) or all(x > y for x, y in pairwise(axis)))):
        raise ValueError("Provide one strictly monotonic Raman shift per channel.")
    if pitch is not None and (len(pitch) != 2 or not _numbers(pitch) or min(pitch) <= 0):
        raise ValueError("Enter positive X and Y steps or leave both empty for pixels.")


def map_series(layers):
    """Stable tree identities independent of spectrum ordering."""
    return tuple((layer.data.uid, layer.data.name, len(layer.data.depths), layer.series) for layer in layers)


def map_groups(entries):
    groups = {}
    for index, (uid, name, depth, *extra) in enumerate(entries):
        label = "3D map series" if depth else "2D map series"
        if extra and extra[0]:
            label = "2D · " + extra[0]
        groups.setdefault(label, []).append((index, uid, name))
    for label in sorted(groups, key=lambda x: x=="3D map series"):
        yield label, groups[label]


class _Scratch:
    """An unsaved import is private and independent of the selected NPY file."""
    def __init__(self):
        self.file = tempfile.TemporaryFile()
        finalize(self, self.file.close)
        self.lock = Lock()

    def read(self, offset, size):
        with self.lock:
            self.file.seek(offset)
            return self.file.read(size)


@dataclass(frozen=True, slots=True)
class MapData:
    uid: str
    name: str
    shape: tuple[int, int, int]
    dtype: str
    axis: tuple[float, ...]
    pitch: tuple[float, float] | None
    keys: tuple[str, ...] = field(repr=False)
    source: Path | _Scratch = field(repr=False, compare=False)
    depths: tuple[float, ...] = ()
    plane: int = 0
    section: tuple = ()  # source revision, origin XYZ, U/V steps and valid row spans
    step: int = field(init=False)
    revision: str = field(init=False)

    def __post_init__(self):
        rows, columns, channels = self.shape
        count = len(self.depths) or 1
        if (type(self.plane) is not int or not 0 <= self.plane < count or
                self.depths and (count < 2 or not _numbers(self.depths) or
                                 any(a >= b for a, b in zip(self.depths, self.depths[1:])))):
            raise ValueError("Invalid Z axis.")
        step = _check_data((rows * count, columns, channels), self.dtype)
        if (not isinstance(self.uid, str) or not re.fullmatch("[0-9a-f]{32}", self.uid)
                or not isinstance(self.name, str) or not self.name or len(self.name) > 1024
                or len(self.keys) != count * rows * ((columns + step - 1) // step)
                or any(not isinstance(key, str) or not _DIGEST.fullmatch(key) for key in self.keys)):
            raise ValueError("Invalid Raman map index.")
        if self.section:
            source, origin, du, dv, spans = self.section
            if (self.depths or not _DIGEST.fullmatch(source)
                    or any(len(vec) != 3 or not _numbers(vec) for vec in (origin, du, dv))
                    or len(spans) != rows or any(type(a) is not int or type(b) is not int or
                                                 not 0 <= a <= b <= columns for a, b in spans)
                    or not any(a < b for a, b in spans)):
                raise ValueError("Invalid section geometry.")
        _validate_axes(self.axis, channels, self.pitch)
        object.__setattr__(self, "step", step)
        object.__setattr__(self, "revision", sha256(self.encode()).hexdigest())

    def encode(self):
        fields = [1, self.uid, self.name, self.shape, self.dtype, self.axis, self.pitch, self.keys]
        if self.depths:
            fields[0] = 2
            fields.append(self.depths)
        if self.section:
            fields[0] = 3
            fields.append(self.section)
        return json.dumps(fields,
                          ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()

    def validate_box(self, box):
        rows, cols, _ = self.shape
        if (len(box) != 4 or any(type(i) is not int for i in box)
                or not 0 <= box[0] < box[2] <= cols or not 0 <= box[1] < box[3] <= rows):
            raise ValueError("Select a rectangle inside the map.")

    def valid_count(self, box):
        x, y, right, bottom = box
        if not self.section:
            return (right-x)*(bottom-y)
        return sum(max(0, min(right, b)-max(x, a)) for a, b in self.section[-1][y:bottom])

    def channels(self, band):
        if len(band) != 2 or not _numbers(band) or band[0] > band[1]:
            raise ValueError("Enter a valid Raman shift interval.")
        selected = [i for i, x in enumerate(self.axis) if band[0] <= x <= band[1]]
        if not selected:
            raise ValueError("The interval contains no measured channels.")
        return slice(selected[0], selected[-1] + 1)

    @property
    def caption(self):
        return f"{self.name} · Z {self.depths[self.plane]:g} µm" if self.depths else self.name

    @property
    def grid_shape(self):
        return (len(self.depths), *self.shape) if self.depths else self.shape

    def all_blocks(self):
        for plane in range(len(self.depths) or 1):
            yield from self.blocks(self.extent, plane=plane)

    def reader(self):
        if isinstance(self.source, Path) and self.source.suffix.lower() == ".scp":
            from vibrational_finder.io.core_project import map_blocks
            return map_blocks(self)
        return _source(self.source)

    def blocks(self, box, *, plane=None):
        self.validate_box(box)
        x0, y0, x1, y1 = box
        _, cols, channels = self.shape
        stride = channels * _FORMATS[self.dtype][1]
        per_row = (cols + self.step - 1) // self.step
        with self.reader() as read:
            offset = (self.plane if plane is None else plane) * self.shape[0]
            for y in range(y0, y1):
                for left in range(x0 // self.step * self.step, x1, self.step):
                    checkpoint()
                    key = self.keys[(offset + y) * per_row + left // self.step]
                    count = min(self.step, cols - left)
                    payload = read(key, ((offset + y) * cols + left) * stride, count * stride)
                    if len(payload) != count * stride:
                        raise ValueError("Invalid Raman map block.")
                    yield y, left, count, key, payload

    @property
    def extent(self):
        return (0, 0, self.shape[1], self.shape[0])


@contextmanager
def _source(source):
    if isinstance(source, Path):
        from vibrational_finder.io.project_sqlite import map_reader
        with map_reader(source) as get:
            yield lambda key, offset, size: get(key, size)
    else:
        def read(key, offset, size):
            payload = source.read(offset, size)
            if sha256(payload).hexdigest() != key:
                raise ValueError("Invalid Raman map block.")
            return payload
        yield read


@dataclass(frozen=True, slots=True)
class MapLayer:
    data: MapData
    band: Band
    box: Box
    # Saved layers keep only the key. A recomputed image is staged until Save.
    image: bytes | str = field(repr=False)
    markers: tuple = ()
    series: str = ""

    def __post_init__(self):
        if not isinstance(self.series, str) or len(self.series)>128 or (self.series and self.data.depths):
            raise ValueError("Invalid map series.")
        self.data.validate_box(self.box)
        self.data.channels(self.band)
        if self.markers and (len(self.markers)!=3 or any(
                type(i) is not int or not -1 <= i < len(self.data.axis) or not _numbers((lo,hi))
                or hi < lo or not isinstance(label,str) or len(label)>1024 for i,lo,hi,label in self.markers)):
            raise ValueError("Invalid RGB markers.")
        if isinstance(self.image, str):
            if not isinstance(self.data.source, Path) or not _DIGEST.fullmatch(self.image):
                raise ValueError("Invalid Raman map image.")
        elif type(self.image) is not bytes or len(self.image) != self.image_size:
            raise ValueError("Invalid Raman map image.")

    @property
    def image_size(self):
        return prod(self.data.shape[:2]) * 8

    def pixels(self):
        if isinstance(self.image, bytes):
            return self.image
        with _source(self.data.source) as read:
            result = read(self.image, 0, self.image_size)
        if len(result) != self.image_size:
            raise ValueError("Invalid Raman map image.")
        return result

    def __deepcopy__(self, memo):
        # The snapshot shares immutable content, never a cursor or a live transaction.
        return self


def import_map(path, axis, pitch=None, *, dz=None):
    path = Path(path)
    with path.open("rb") as src:
        return read_map_stream(path.name, src, axis, pitch, dz=dz)


def read_map_stream(name, src, axis, pitch=None, *, dz=None):
    """Decode a regular NPY stream using the same checks for imports and plugins."""
    import numpy as np
    scratch = _Scratch()
    try:
        grid, dtype = _read_npy_header(src, 4 if dz is not None else 3)
        shape = grid[-3:]
        rows, cols, channels = shape
        total_rows = prod(grid[:-2])
        step = _check_data((total_rows, cols, channels), dtype)
        depths = ()
        if dz is not None:
            if not isfinite(dz) or dz <= 0 or grid[0] < 2:
                raise ValueError("A volume requires at least two slices and a positive Z step.")
            depths = tuple(i * dz for i in range(grid[0]))
        _validate_axes(axis, channels, pitch)
        size = _FORMATS[dtype][1] * channels
        keys = []
        pixels = np.empty(rows * cols, dtype="<f8")
        start = 0
        for block in iter_npy_blocks(src, total_rows, cols, size, step):
            values = np.frombuffer(block, "<" + _FORMATS[dtype][0]).reshape(-1, channels)
            if not np.isfinite(values).all():
                raise ValueError("Raman map contains non-finite intensities.")
            scratch.file.write(block)
            keys.append(sha256(block).hexdigest())
            stop = start + len(values)
            if start < len(pixels):
                pixels[start:stop] = values.mean(axis=1, dtype=np.float64)
            report_task_progress(stop, total_rows * cols, "Importing Raman map…")
            start = stop
        scratch.file.flush()
        if not np.isfinite(pixels).all():
            raise ValueError("Raman map contains non-finite intensities.")
        data = MapData(uuid4().hex, name, shape, dtype, tuple(axis), pitch, tuple(keys), scratch, depths)
        return MapLayer(data, (min(axis), max(axis)), (0, 0, 1, 1), pixels.tobytes())
    except BaseException:
        scratch.file.close()
        raise


def _unpack(raw, code):
    values = array(code, raw)
    if sys.byteorder != "little":
        values.byteswap()
    return values


def _compute(data, box, band=None, *, plane=None):
    """At most one row-local block and one float64 accumulator per operation."""
    try:
        import numpy as np
    except ImportError:
        np = None
    _, columns, n = data.shape
    x0, y0, x1, y1 = box
    channel = data.channels(band) if band is not None else None
    count = (x1-x0)*(y1-y0) if channel else data.valid_count(box)
    if not count:
        raise ValueError("The selection is outside the scan.")
    length = count if channel else n
    result = np.zeros(length, dtype="<f8") if np is not None else array("d", [0.]) * length
    for row, left, width, _, raw in data.blocks(box, plane=plane):
        a, b = max(0, x0 - left), min(width, x1 - left)
        if data.section and not channel:
            first, last = data.section[-1][row]
            a, b = max(a, first-left), min(b, last-left)
            if a >= b:
                continue
        if np is not None:
            block = np.frombuffer(raw, "<" + _FORMATS[data.dtype][0]).reshape(width, n)
            if channel:
                offset = row * columns + left
                result[offset:offset+width] = block[:, channel].mean(axis=1, dtype=np.float64)
            else:
                result += block[a:b].sum(axis=0, dtype=np.float64)
        else:
            block = _unpack(raw, _FORMATS[data.dtype][0])
            for i in range(a, b):
                if channel:
                    result[row * columns + left + i] = sum(block[i*n+channel.start:i*n+channel.stop]) / (
                        channel.stop - channel.start)
                else:
                    for k in range(n):
                        result[k] += block[i*n+k]
        if left + width >= x1:
            report_task_progress(row + 1 - y0, y1 - y0, "Reading map…")
    if not (np.isfinite(result).all() if np is not None else all(map(isfinite, result))):
        raise ValueError("Raman map contains non-finite intensities.")
    if channel:
        if np is None and sys.byteorder != "little":
            result.byteswap()
        return result.tobytes()
    return tuple(float(value) / count for value in result)


def intensity_image(data, band, *, plane=None):
    """Mean of the sampled channels inside the closed interval, in original intensity units."""
    return _compute(data, data.extent, band, plane=plane)


def mean_spectrum(data, box, *, plane=None):
    data.validate_box(box)
    return _compute(data, box, plane=plane)
