"""Experimental ROI adapter and bounded NPY ingest for dense Raman maps."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from itertools import pairwise
from math import isfinite, prod
from os import fstat
from pathlib import Path
from stat import S_ISREG
from struct import unpack_from
from sys import maxsize
from typing import TYPE_CHECKING, BinaryIO, Literal

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.core.scientific_core_runtime import require_scientific_core
from vibrational_finder.core.task_runtime import run_core_task
from vibrational_finder.plugin_api.background import SpectrumView

if TYPE_CHECKING:
    from scientific_core.data import ChunkedArray
    from scientific_core.transport.chunks import ChunkManifest, ChunkStore


_DType = Literal["f32", "f64"]
_FORMATS = {"f32": ("f", 4), "f64": ("d", 8)}
_MAX_NPY_HEADER_BYTES = 10_000
_DEFAULT_ROI_LIMIT = 16 * 1024**2


@dataclass(frozen=True, slots=True)
class RamanMapRegion:
    """A packed little-endian (rows, columns, channels) selection, in C order."""

    origin: tuple[int, int, int]
    shape: tuple[int, int, int]
    raman_shift: tuple[float, ...]
    intensity_unit: str
    dtype: _DType
    payload: bytes = field(repr=False)

    def spectrum(self, row: int, column: int) -> SpectrumView:
        """Decode one spectrum by its zero-based coordinates in the original map."""
        y0, x0, _ = self.origin
        rows, columns, channels = self.shape
        if (type(row) is not int or type(column) is not int
                or not (y0 <= row < y0 + rows and x0 <= column < x0 + columns)):
            raise IndexError("Pixel is outside the loaded Raman region.")
        code, width = _FORMATS[self.dtype]
        offset = ((row - y0) * columns + column - x0) * channels * width
        intensity = unpack_from(f"<{channels}{code}", self.payload, offset)
        return SpectrumView(self.raman_shift, intensity, "cm-1", self.intensity_unit)


@dataclass(frozen=True, slots=True)
class RamanVolumeSlice:
    """A single calibrated Z plane, cropped to an XY region and channel range."""

    z_index: int
    z_um: float
    x_um: tuple[float, ...]
    y_um: tuple[float, ...]
    region: RamanMapRegion


def _bounded(selection: slice, extent: int) -> slice:
    if type(selection) is not slice or (
        selection.step is not None and (type(selection.step) is not int or selection.step != 1)
    ):
        raise ValueError("A Raman map ROI requires contiguous slices.")
    start = 0 if selection.start is None else selection.start
    stop = extent if selection.stop is None else selection.stop
    if type(start) is not int or type(stop) is not int or not 0 <= start < stop <= extent:
        raise ValueError("A Raman map ROI must be nonempty and inside the map.")
    return slice(start, stop)


def _validate_shape(shape: tuple[int, ...], rank: Literal[3, 4] = 3) -> None:
    if type(shape) is not tuple or len(shape) != rank or any(type(n) is not int or n <= 0 for n in shape):
        axes = "rows, columns, channels" if rank == 3 else "depths, rows, columns, channels"
        raise ValueError(f"Expected a nonempty ({axes}) Raman map.")


def _calibrated_axis(raman_shift: Sequence[float], count: int) -> tuple[float, ...]:
    if len(raman_shift) != count:
        raise ValueError("Raman shift axis must match the map's channel count.")
    axis = tuple(map(float, raman_shift))
    if not all(map(isfinite, axis)):
        raise ValueError("Raman shift axis must contain finite values.")
    return axis


def _spatial_axis(values: Sequence[float], count: int, name: str) -> tuple[float, ...]:
    if len(values) != count:
        raise ValueError(f"{name} axis must match the volume dimension.")
    axis = tuple(map(float, values))
    if not all(map(isfinite, axis)):
        raise ValueError(f"{name} axis must contain finite coordinates in µm.")
    if len(axis) > 1:
        ascending = axis[0] < axis[1]
        if not all(a < b if ascending else a > b for a, b in pairwise(axis)):
            raise ValueError(f"{name} axis must be strictly monotone.")
    return axis


def _chunked_array(
    store: ChunkStore, manifest: ChunkManifest, shape: tuple[int, ...], dtype: _DType,
    max_output_bytes: int,
) -> ChunkedArray:
    require_scientific_core()
    from scientific_core.data import ArrayDescriptor, ChunkedArray

    descriptor = ArrayDescriptor(manifest.logical, shape, dtype, _FORMATS[dtype][1])
    return ChunkedArray(store, manifest, descriptor, max_output_bytes=max_output_bytes)


class RamanMapReader:
    """Bind Finder metadata to a host-owned Core manifest without reading its blocks.

    Call from the existing worker for background reads. The owner chooses the
    store and its shared read budget. The manifest's ordering must be trusted;
    Core verifies the bytes of each touched block, not of unrelated blocks.
    """

    def __init__(
        self, store: ChunkStore, manifest: ChunkManifest, shape: tuple[int, int, int],
        raman_shift: Sequence[float], *, intensity_unit: str, dtype: _DType = "f64",
        max_output_bytes: int = _DEFAULT_ROI_LIMIT,
    ) -> None:
        _validate_shape(shape)
        if dtype not in ("f32", "f64") or not isinstance(intensity_unit, str):
            raise ValueError("Expected a supported Raman map dtype and text intensity unit.")
        axis = _calibrated_axis(raman_shift, shape[2])

        self._array = _chunked_array(store, manifest, shape, dtype, max_output_bytes)
        self._axis = axis
        self._dtype = dtype
        self._intensity_unit = intensity_unit

    def read(self, *, rows: slice, columns: slice, channels: slice = slice(None)) -> RamanMapRegion:
        """Read a half-open rectangle and optional channel range in the existing Core scope."""
        height, width, count = self._array.descriptor.shape
        y = _bounded(rows, height)
        x = _bounded(columns, width)
        shift = _bounded(channels, count)
        region = (y, x, shift)
        selection = run_core_task(lambda: self._array.read(region), memory_bytes=self._array.plan(region).working_bytes)
        return RamanMapRegion(
            (y.start, x.start, shift.start), selection.shape, self._axis[shift],
            self._intensity_unit, self._dtype, selection.payload,
        )


_VOLUME_AXES = (("z", "um"), ("y", "um"), ("x", "um"), ("raman-shift", "cm-1"))


class RamanVolumeReader:
    """Read calibrated Z/XY selections from a trusted (Z, Y, X, Raman shift) manifest.

    Construction does not open payload blocks. Call on the existing worker;
    a slice uses its cancellation scope and the owner's Core memory budget.
    """

    def __init__(
        self, store: ChunkStore, manifest: ChunkManifest, shape: tuple[int, int, int, int],
        raman_shift: Sequence[float], *, x_um: Sequence[float], y_um: Sequence[float], z_um: Sequence[float],
        intensity_unit: str, dtype: _DType = "f64", max_output_bytes: int = _DEFAULT_ROI_LIMIT,
    ) -> None:
        self._configure(shape, raman_shift, x_um, y_um, z_um, dtype, intensity_unit)
        array = _chunked_array(store, manifest, shape, dtype, max_output_bytes)
        self._blocks = lambda: store.iter_blocks(manifest)
        self._read = lambda slices: run_core_task(
            lambda: array.read(slices), memory_bytes=array.plan(slices).working_bytes)

    def _configure(self, shape, raman_shift, x_um, y_um, z_um, dtype, intensity_unit):
        _validate_shape(shape, 4)
        if dtype not in ("f32", "f64") or not isinstance(intensity_unit, str):
            raise ValueError("Expected a supported Raman map dtype and text intensity unit.")
        depths, height, width, count = shape
        self._x = _spatial_axis(x_um, width, "X")
        self._y = _spatial_axis(y_um, height, "Y")
        self._z = _spatial_axis(z_um, depths, "Z")
        self._axis = _calibrated_axis(raman_shift, count)
        self._shape = shape
        self._dtype = dtype
        self.intensity_unit = intensity_unit

    @property
    def shape(self) -> tuple[int, int, int, int]:
        return self._shape

    def export_grid(self, path):
        from scientific_core.data import ScientificAxis, ScientificDataDescriptor
        from vibrational_finder.plugin_host.scientific_sdk import export_grid

        vectors = (self._z, self._y, self._x, self._axis)
        axes = tuple(ScientificAxis(key, unit, -1 if values[-1] < values[0] else 1)
                     for (key, unit), values in zip(_VOLUME_AXES, vectors))
        labels = ScientificDataDescriptor("intensity", self.intensity_unit, axes)
        if self._blocks is None:
            raise ValueError("This volume is already stored as a Core grid.")
        return export_grid(path, self._blocks(), labels, vectors, dtype=self._dtype)

    @classmethod
    def from_file(cls, file):
        """Borrow an open ProjectFile. Only axis vectors and requested windows are read."""
        entries = file.arrays()
        arrays = {ref: desc for ref, desc, _ in entries}
        candidates = [(ref, d, labels) for ref, d, labels in entries if labels and len(d.shape) == 4
                      and labels.quantity == "intensity" and d.byte_order == "little"
                      and tuple((a.quantity, a.unit) for a in labels.axes) == _VOLUME_AXES]
        if len(candidates) != 1:
            raise ValueError("Select a single calibrated Raman volume.")
        ref, desc, labels = candidates[0]
        grid = file.grid(ref)
        if grid is None or grid.missing or grid.uncertainty:
            raise ValueError("For masked or uncertain samples use the SDK read_grid function.")
        if desc.dtype not in _FORMATS or desc.item_size != _FORMATS[desc.dtype][1]:
            raise ValueError("Unsupported volume precision.")
        def vector(key, n):
            d = arrays[key]
            if (d.dtype, d.item_size, d.byte_order, d.shape) != ("f64", 8, "little", (n,)):
                raise ValueError("Invalid volume calibration.")
            raw = file.read_array(key, (slice(0, n),), max_output_bytes=_DEFAULT_ROI_LIMIT).payload
            return unpack_from(f"<{n}d", raw)
        z, y, x, shift = (vector(k, n) for k, n in zip(grid.coordinates, desc.shape, strict=True))
        self = cls.__new__(cls)
        self._configure(desc.shape, shift, x, y, z, desc.dtype, labels.unit)
        self._blocks = None
        self._read = lambda slices: run_core_task(
            lambda: file.read_array(ref, slices, max_output_bytes=_DEFAULT_ROI_LIMIT))
        return self

    @property
    def x_um(self) -> tuple[float, ...]:
        return self._x

    @property
    def y_um(self) -> tuple[float, ...]:
        return self._y

    @property
    def z_um(self) -> tuple[float, ...]:
        return self._z

    def depth_indices(self, depths: slice) -> range:
        """Validate a half-open depth interval without reading the volume."""
        selected = _bounded(depths, self.shape[0])
        return range(selected.start, selected.stop)

    def read_slice(
        self, *, z_index: int, rows: slice = slice(None), columns: slice = slice(None),
        channels: slice = slice(None),
    ) -> RamanVolumeSlice:
        """Select one zero-based Z index and half-open rows, columns, and channels."""
        depths, height, width, count = self.shape
        if type(z_index) is not int or not 0 <= z_index < depths:
            raise ValueError("Raman volume Z index is outside the volume.")
        y = _bounded(rows, height)
        x = _bounded(columns, width)
        shift = _bounded(channels, count)
        slices = (slice(z_index, z_index + 1), y, x, shift)
        selected = self._read(slices)
        region = RamanMapRegion(
            (y.start, x.start, shift.start), selected.shape[1:], self._axis[shift],
            self.intensity_unit, self._dtype, selected.payload,
        )
        return RamanVolumeSlice(z_index, self._z[z_index], self._x[x], self._y[y], region)


def _read_npy_header(source: BinaryIO, rank: Literal[3, 4] | None) -> tuple[tuple[int, ...], _DType]:
    from numpy import dtype as numpy_dtype
    from numpy.lib import format as npy

    info = fstat(source.fileno())
    if not S_ISREG(info.st_mode):
        raise ValueError("Expected a regular NPY file.")
    version = npy.read_magic(source)
    if version == (1, 0):
        length_bytes, read_header = 2, npy.read_array_header_1_0
    elif version == (2, 0):
        length_bytes, read_header = 4, npy.read_array_header_2_0
    else:
        raise ValueError("Expected an NPY 1.0 or 2.0 file.")
    # NumPy checks its header limit after reading the advertised length.
    length_position = source.tell()
    raw_length = source.read(length_bytes)
    if len(raw_length) != length_bytes or not 0 < int.from_bytes(raw_length, "little") <= _MAX_NPY_HEADER_BYTES:
        raise ValueError("Invalid or oversized NPY header.")
    source.seek(length_position)
    shape, fortran_order, dtype = read_header(source, max_header_size=_MAX_NPY_HEADER_BYTES)
    _validate_shape(shape, rank if rank is not None else (4 if len(shape) == 4 else 3))
    if fortran_order or dtype not in (numpy_dtype("<f4"), numpy_dtype("<f8")):
        raise ValueError("Expected C-order little-endian float32 or float64 NPY data.")
    if info.st_size - source.tell() != prod(shape) * dtype.itemsize:
        raise ValueError("NPY file size does not match the map shape and dtype.")
    return shape, "f32" if dtype.itemsize == 4 else "f64"


def _write_npy_blocks(
    source: BinaryIO, store: ChunkStore, shape: tuple[int, ...], precision: _DType, spectra_per_block: int,
) -> ChunkManifest:
    rows = prod(shape[:-2])
    columns, channels = shape[-2:]
    spectrum_bytes = channels * _FORMATS[precision][1]
    columns_per_block = min(columns, spectra_per_block, store.max_block // spectrum_bytes)
    if (not columns_per_block or rows * columns * spectrum_bytes > store.max_total
            or rows * ((columns + columns_per_block - 1) // columns_per_block) > store.max_blocks):
        raise ValueError("Raman map exceeds configured chunk store limits.")

    return store.write(iter_npy_blocks(source, rows, columns, spectrum_bytes, columns_per_block))


def iter_npy_blocks(source: BinaryIO, rows: int, columns: int, spectrum_bytes: int,
                    columns_per_block: int) -> Iterator[bytes]:
    """Keep row boundaries identical for Core's chunk store and single-file projects."""
    for _ in range(rows):
        for column in range(0, columns, columns_per_block):
            checkpoint()
            size = min(columns_per_block, columns - column) * spectrum_bytes
            payload = source.read(size)
            if len(payload) != size:
                raise ValueError("NPY map was truncated during import.")
            yield payload
    if source.read(1):
        raise ValueError("NPY map grew during import.")


def _check_import_options(spectra_per_block: int, intensity_unit: str) -> None:
    if type(spectra_per_block) is not int or spectra_per_block <= 0:
        raise ValueError("Expected a positive number of spectra per block.")
    if not isinstance(intensity_unit, str):
        raise ValueError("Expected a text intensity unit.")


def import_npy_raman_map(
    path: str | Path, store: ChunkStore, raman_shift: Sequence[float], *,
    intensity_unit: str, spectra_per_block: int = 32,
) -> RamanMapReader:
    """Scan a stable NPY file once, writing bounded, row-local blocks to Core.

    The caller owns the store. Use a private temporary store for a pilot:
    after I/O failure or cancellation, it can contain unreferenced blocks,
    but no reader is returned. The source is not needed for later ROI reads.
    """
    _check_import_options(spectra_per_block, intensity_unit)

    def ingest() -> RamanMapReader:
        with Path(path).open("rb") as source:
            shape, precision = _read_npy_header(source, 3)
            rows, columns, channels = shape
            axis = _calibrated_axis(raman_shift, channels)
            manifest = _write_npy_blocks(source, store, shape, precision, spectra_per_block)
        return RamanMapReader(
            store, manifest, (rows, columns, channels), axis,
            intensity_unit=intensity_unit, dtype=precision,
        )

    return run_core_task(ingest)


def import_npy_raman_volume(
    path: str | Path, store: ChunkStore, raman_shift: Sequence[float], *,
    x_um: Sequence[float], y_um: Sequence[float], z_um: Sequence[float],
    intensity_unit: str, spectra_per_block: int = 32, max_output_bytes: int = _DEFAULT_ROI_LIMIT,
) -> RamanVolumeReader:
    """Stream a C-order XYZ NPY once; reuse its row-local Core blocks for Z and XY reads.

    Axes are validated before payload writes. As with the XY importer, the
    caller owns the store and any unreferenced blocks after a failed import.
    """
    _check_import_options(spectra_per_block, intensity_unit)
    if type(max_output_bytes) is not int or not 0 <= max_output_bytes <= maxsize:
        raise ValueError("Expected a nonnegative byte limit.")

    def ingest() -> RamanVolumeReader:
        with Path(path).open("rb") as source:
            shape, precision = _read_npy_header(source, 4)
            depths, rows, columns, channels = shape
            x = _spatial_axis(x_um, columns, "X")
            y = _spatial_axis(y_um, rows, "Y")
            z = _spatial_axis(z_um, depths, "Z")
            axis = _calibrated_axis(raman_shift, channels)
            manifest = _write_npy_blocks(source, store, shape, precision, spectra_per_block)
        return RamanVolumeReader(
            store, manifest, (depths, rows, columns, channels), axis, x_um=x, y_um=y, z_um=z,
            intensity_unit=intensity_unit, dtype=precision, max_output_bytes=max_output_bytes,
        )

    return run_core_task(ingest)
