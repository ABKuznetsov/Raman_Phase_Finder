"""JSON for phase-subtraction annotations stored on a derived spectrum."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict
import json
from math import isfinite, nan

from vibrational_finder.core.phase_fit import FittedBand, GAUSSIAN_ID, GAUSSIAN_VERSION, PhaseSubtractionFit


PHASE_SUBTRACTION_METADATA = "phase_subtraction"
BackgroundTrace = tuple[tuple[float, ...], tuple[float, ...]]


def _plain_axis(values: Sequence[float]) -> list[float]:
    # Live fits can provide arrays whose native conversion also strips scalar wrappers.
    tolist = getattr(values, "tolist", None)
    return tolist() if callable(tolist) else list(values)


def pack_subtraction(fit: PhaseSubtractionFit, phases: Mapping[str, tuple[str, str]]) -> str:
    return json.dumps({"phases": phases, "bands": [asdict(band) for band in fit.bands],
                       "background": [_plain_axis(fit.x), _plain_axis(fit.background)],
                       "peak_shape_id": fit.peak_shape_id, "peak_shape_version": fit.peak_shape_version},
                      ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _coordinate(value: object) -> float:
    if value is None:
        return nan
    if not isinstance(value, (int, float, str)):
        raise ValueError("Invalid background coordinate.")
    return float(value)


def _shape(value: object) -> tuple[int, ...]:
    """Distinguish a numeric array of the wrong rank from corrupt coordinates."""
    if not isinstance(value, list):
        _coordinate(value)
        return ()
    shape = _shape(value[0]) if value else ()
    if any(_shape(item) != shape for item in value[1:]):
        raise ValueError("Ragged background axis.")
    return (len(value), *shape)


def _background_axis(value: object) -> tuple[float, ...] | None:
    if isinstance(value, list) and not any(isinstance(item, list) for item in value):
        return tuple(_coordinate(item) for item in value)
    _shape(value)
    return None


def unpack_subtraction(value: str) -> tuple[dict[str, tuple[str, str]], tuple[FittedBand, ...], BackgroundTrace | None]:
    phases, bands, background, _ = subtraction_details(value)
    return phases, bands, background


def subtraction_details(value: str):
    """Read the recorded model alongside its curves without resolving a plugin."""
    shape = (GAUSSIAN_ID, GAUSSIAN_VERSION)
    try:
        data = json.loads(value)
        phases = {key: (str(name), str(color)) for key, (name, color) in data["phases"].items()}
        background = None
        if "background" in data:
            x, y = (_background_axis(axis) for axis in data["background"])
            if (x is not None and y is not None and len(x) == len(y) > 1
                    and all(map(isfinite, x)) and all(map(isfinite, y))
                    and all(right > left for left, right in zip(x, x[1:]))):
                background = (x, y)
        if all(isinstance(data.get(key), str) and data[key] for key in ("peak_shape_id", "peak_shape_version")):
            shape = data["peak_shape_id"], data["peak_shape_version"]
        return phases, tuple(FittedBand(**band) for band in data["bands"]), background, shape
    except (AttributeError, KeyError, TypeError, ValueError):
        return {}, (), None, shape
