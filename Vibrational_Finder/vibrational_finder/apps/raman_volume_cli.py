"""Read calibrated ROIs from a Raman (z, y, x, channel) NPY or Core volume."""

from argparse import ArgumentParser
from collections import Counter
from contextlib import ExitStack
import json
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, is_zipfile

from vibrational_finder.core.scientific_core_runtime import require_scientific_core


def _load_axes(path: Path):
    import numpy as np

    axes = {}
    with path.open("rb") as source:
        if not is_zipfile(source):
            raise ValueError("Expected an NPZ calibration sidecar.")
        source.seek(0)
        with np.load(source, allow_pickle=False) as archive:
            for name in ("x_um", "y_um", "z_um", "shift_cm1"):
                if name not in archive.files:
                    raise ValueError(f"Calibration sidecar is missing {name}.")
                values = archive[name]
                if not isinstance(values, np.ndarray) or values.ndim != 1 or values.dtype.kind not in "iuf":
                    raise ValueError(f"Calibration axis {name} must be a one-dimensional real numeric array.")
                axes[name] = values
    return axes


def _component_map(labels, values) -> dict:
    from vibrational_finder.services.raman_roi_components import COMPONENT_CLASSES

    counts = Counter(values)
    return {
        "labels": labels,
        "classes": COMPONENT_CLASSES,
        "counts": {name: counts[label] for label, name in enumerate(COMPONENT_CLASSES)},
    }


def _summarize(reader, store, roi, channels: slice, *, component_options: dict | None = None) -> dict:
    z, y0, y1, x0, x1 = roi
    before = store.cache_metrics().misses if store else None
    selected = reader.read_slice(z_index=z, rows=slice(y0, y1), columns=slice(x0, x1), channels=channels)
    misses = store.cache_metrics().misses - before if store else None
    region = selected.region
    try:
        point = region.spectrum(y0, x0)
    except ValueError:
        if component_options is None:
            raise
        first_pixel = None
    else:
        first_pixel = {"shift_cm1": point.x, "intensity": point.y}
    summary = {
        "z_index": selected.z_index,
        "z_um": selected.z_um,
        "origin": region.origin,
        "shape": region.shape,
        "y_um": selected.y_um,
        "x_um": selected.x_um,
        "output_bytes": len(region.payload),
        "cache_miss_delta": misses,
        "first_pixel": first_pixel,
    }
    if component_options is not None:
        from vibrational_finder.services.raman_roi_components import classify_roi_components

        labels = classify_roi_components(region, **component_options)
        summary["component_map"] = _component_map(labels, (label for row in labels for label in row))
    return summary


def _summarize_volume(reader, store, roi, channels: slice, *, component_options: dict) -> dict:
    from vibrational_finder.services.raman_roi_components import classify_volume_components

    z0, z1, y0, y1, x0, x1 = roi
    before = store.cache_metrics().misses if store else None
    selected = classify_volume_components(
        reader, depths=slice(z0, z1), rows=slice(y0, y1), columns=slice(x0, x1),
        channels=channels, **component_options,
    )
    misses = store.cache_metrics().misses - before if store else None
    labels = selected.labels
    return {
        "origin": selected.origin,
        "shape": selected.shape,
        "z_um": selected.z_um,
        "y_um": selected.y_um,
        "x_um": selected.x_um,
        "cache_miss_delta": misses,
        "component_map": _component_map(labels, (label for plane in labels for row in plane for label in row)),
    }


def main(argv: list[str] | None = None) -> int:
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("cube", type=Path, help="C-order little-endian float32 or float64 NPY volume or calibrated SCP volume")
    parser.add_argument("--export-scp", type=Path, help="Save a new standalone calibrated Core volume")
    parser.add_argument("axes", nargs="?", type=Path, help="NPZ sidecar with x_um, y_um, z_um and shift_cm1")
    regions = parser.add_mutually_exclusive_group(required=True)
    regions.add_argument(
        "--roi", nargs=5, action="append", type=int, metavar=("Z", "Y0", "Y1", "X0", "X1"),
        help="Zero-based slice and half-open row/column intervals; repeat to read multiple ROIs",
    )
    regions.add_argument(
        "--volume-roi", nargs=6, action="append", type=int, metavar=("Z0", "Z1", "Y0", "Y1", "X0", "X1"),
        help="Half-open depth/row/column intervals for component classification; repeat to classify multiple ROIs",
    )
    parser.add_argument("--channels", nargs=2, type=int, metavar=("START", "STOP"), help="Half-open channel range")
    parser.add_argument("--spectra-per-block", type=int, default=4, help="Maximum spectra per chunk (default: 4)")
    parser.add_argument("--intensity-unit", default="counts", help="Intensity unit in the JSON summary")
    classifier = parser.add_argument_group("optional component map", "Requires both marker lists and --min-span.")
    classifier.add_argument("--marker-a", type=float, nargs="+", metavar="CM1", help="Component A Raman shifts")
    classifier.add_argument("--marker-b", type=float, nargs="+", metavar="CM1", help="Component B Raman shifts")
    classifier.add_argument("--min-span", type=float, help="Minimum raw intensity span, in the volume's intensity unit")
    classifier.add_argument("--marker-tolerance", type=float, help="Marker tolerance in cm-1 (default: 3.0)")
    classifier.add_argument("--min-markers", type=int, help="Minimum matched markers for a component (default: 2)")
    args = parser.parse_args(argv)
    channels = slice(*args.channels) if args.channels else slice(None)
    component_options = None
    if args.volume_roi is not None or any(value is not None for value in (
        args.marker_a, args.marker_b, args.min_span, args.marker_tolerance, args.min_markers,
    )):
        if args.marker_a is None or args.marker_b is None or args.min_span is None:
            parser.error("component classification requires --marker-a, --marker-b and --min-span")
        if not isfinite(args.min_span) or args.min_span < 0:
            parser.error("--min-span must be finite and nonnegative")
        component_options = {"markers_a": args.marker_a, "markers_b": args.marker_b, "min_span": args.min_span}
        if args.marker_tolerance is not None:
            component_options["tolerance_cm1"] = args.marker_tolerance
        if args.min_markers is not None:
            component_options["min_markers"] = args.min_markers

    try:
        require_scientific_core()
        from scientific_core.transport.chunks import ChunkStore
        from scientific_core.transport.memory import MemoryBudget

        from scientific_core.sdk import Application
        from vibrational_finder.services.raman_map_roi import import_npy_raman_volume, RamanVolumeReader

        with ExitStack() as stack:
            if args.cube.suffix.lower() == ".scp":
                if args.axes or args.export_scp:
                    raise ValueError("SCP volumes already include calibration.")
                store = None
                reader = RamanVolumeReader.from_file(stack.enter_context(Application.open_project_file(args.cube)))
            else:
                if args.axes is None:
                    raise ValueError("Provide the NPZ calibration for an NPY volume.")
                axes = _load_axes(args.axes)
                directory = stack.enter_context(TemporaryDirectory(prefix="raman-volume-"))
                # Cold reads report how many blocks each selection actually touches.
                store = ChunkStore(directory, memory_budget=MemoryBudget(64 * 1024**2))
                reader = import_npy_raman_volume(
                    args.cube, store, axes["shift_cm1"], x_um=axes["x_um"], y_um=axes["y_um"], z_um=axes["z_um"],
                    intensity_unit=args.intensity_unit, spectra_per_block=args.spectra_per_block,
                )
            output = {
                "shape": reader.shape,
                "intensity_unit": reader.intensity_unit,
            }
            if args.volume_roi is not None:
                output["volume_selections"] = [
                    _summarize_volume(reader, store, roi, channels, component_options=component_options)
                    for roi in args.volume_roi
                ]
            else:
                output["selections"] = [
                    _summarize(reader, store, roi, channels, component_options=component_options) for roi in args.roi
                ]
            if args.export_scp:
                if args.export_scp.suffix.lower() != ".scp" or args.export_scp.exists():
                    raise ValueError("Choose a new .scp path for the volume.")
                _, output["file_id"] = reader.export_grid(args.export_scp)
        text = json.dumps(output, allow_nan=False)
    except (OSError, EOFError, BadZipFile, ValueError, IndexError, MemoryError) as error:
        parser.error(str(error))
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
