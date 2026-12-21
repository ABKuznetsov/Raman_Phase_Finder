"""Portable same-grid smoothing checkpoints; Open and Undo do not execute providers."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from math import isfinite
import re
from types import MappingProxyType

from vibrational_finder.plugin_api.background import MethodRef, Scalar, SpectrumView
from vibrational_finder.plugin_api.processing import SmoothingResult
from vibrational_finder.plugin_host.background_history import (
    background_input_digest as smoothing_input_digest,
    spectrum_view_for_background as spectrum_view_for_smoothing,
)


_RELEASE_HASH = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True, slots=True)
class MaterializedSmoothing:
    method: MethodRef
    input_digest: str
    parameters: Mapping[str, Scalar]
    input: SpectrumView
    result: SmoothingResult

    def __post_init__(self) -> None:
        method = self.method
        if not isinstance(method, MethodRef) or any(
            not isinstance(value, str) or not value.strip()
            for value in (method.plugin_id, method.contribution_id, method.version)
        ) or type(method.contract_version) is not int or method.contract_version < 1:
            raise ValueError("A smoothing result must identify its method and version.")
        if method.digest is not None:
            if not isinstance(method.digest, str) or not _RELEASE_HASH.fullmatch(method.digest):
                raise ValueError("The method release must have a valid SHA-256 digest.")
        elif method.plugin_id != "raman":
            raise ValueError("An external method must pin the release digest.")
        view = self.input
        if not isinstance(view, SpectrumView) or self.input_digest != smoothing_input_digest(view):
            raise ValueError("The smoothing result does not match its saved input.")
        if not isinstance(self.parameters, Mapping):
            raise ValueError("Smoothing parameters must be named values.")
        parameters = dict(self.parameters)
        if any(not isinstance(key, str) or not key or type(value) not in (str, bool, int, float)
               or (type(value) is float and not isfinite(value)) for key, value in parameters.items()):
            raise ValueError("Smoothing parameters must be named finite scalars.")
        result = self.result
        if not isinstance(result, SmoothingResult) or not isinstance(result.warnings, (tuple, list)) or any(
            not isinstance(warning, str) for warning in result.warnings
        ):
            raise ValueError("A smoothing result must contain smoothed samples and optional text warnings.")
        output = SpectrumView(view.x, result.y, view.x_unit, view.y_unit)
        object.__setattr__(self, "parameters", MappingProxyType(parameters))
        object.__setattr__(self, "result", SmoothingResult(output.y, tuple(result.warnings)))

    def __deepcopy__(self, _memo: dict[int, object]) -> MaterializedSmoothing:
        return self
