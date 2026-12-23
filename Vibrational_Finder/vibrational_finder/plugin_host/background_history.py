"""Detached, exact background results kept in processing history."""

from __future__ import annotations

from array import array
from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
from math import isfinite
import re
from struct import pack
from sys import byteorder
from types import MappingProxyType
from typing import TYPE_CHECKING

from vibrational_finder.plugin_api.background import BackgroundResult, MethodRef, Scalar, SpectrumView

if TYPE_CHECKING:
    from vibrational_finder.core.models import SignalTrace
    from vibrational_finder.models import ObservedSpectrum

_RELEASE_HASH = re.compile(r"[0-9a-f]{64}")


def spectrum_view_for_background(spectrum: ObservedSpectrum) -> SpectrumView:
    """Detach numeric input without reordering or converting its units."""
    return SpectrumView(tuple(spectrum.x), tuple(spectrum.y), spectrum.x_unit, spectrum.y_unit)


def background_input_digest(view: SpectrumView | SignalTrace) -> str:
    """Hash the exact input grid, ordinates and units, independently of display settings."""
    stamp = sha256(b"raman-background-input-v1\0")
    for unit in (view.x_unit, view.y_unit):
        body = unit.encode("utf-8", "surrogatepass")
        stamp.update(pack("<Q", len(body)))
        stamp.update(body)
    stamp.update(pack("<Q", len(view.x)))
    for values in (view.x, view.y):
        if byteorder == "little" and hasattr(values, "dtype"):
            buffer = memoryview(values)
            if buffer.format == "d" and buffer.c_contiguous:
                stamp.update(buffer)
                continue
        samples = array("d", values)
        if byteorder != "little":
            samples.byteswap()
        stamp.update(samples)
    return stamp.hexdigest()


@dataclass(frozen=True, slots=True)
class MaterializedBackground:
    """A baseline computation that can be used without its original provider."""

    method: MethodRef
    input_digest: str
    parameters: Mapping[str, Scalar | None]
    background_result: BackgroundResult

    def __post_init__(self) -> None:
        method = self.method
        if not isinstance(method, MethodRef) or any(
            not isinstance(value, str) or not value.strip()
            for value in (method.plugin_id, method.contribution_id, method.version)
        ) or type(method.contract_version) is not int or method.contract_version < 1:
            raise ValueError("A background result must identify its method and version.")
        if method.digest is not None:
            if not isinstance(method.digest, str) or not _RELEASE_HASH.fullmatch(method.digest):
                raise ValueError("The method release must have a valid SHA-256 digest.")
        elif method.plugin_id != "raman":
            raise ValueError("An external method must pin the release digest.")
        result = self.background_result
        if not isinstance(result, BackgroundResult) or self.input_digest != background_input_digest(result.input):
            raise ValueError("The background result does not match its saved input.")
        if not isinstance(self.parameters, Mapping):
            raise ValueError("Background parameters must be named values.")
        parameters = dict(self.parameters)
        for key, value in parameters.items():
            if (not isinstance(key, str) or not key or type(value) not in (str, bool, int, float, type(None))
                    or (type(value) is float and not isfinite(value))):
                raise ValueError("Background parameters must be named finite scalars.")
        object.__setattr__(self, "parameters", MappingProxyType(parameters))

    def __deepcopy__(self, _memo: dict[int, object]) -> MaterializedBackground:
        return self
