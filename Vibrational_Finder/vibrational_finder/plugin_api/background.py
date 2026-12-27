"""The Qt- and array-library-independent baseline correction contract."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Set
from dataclasses import dataclass, field
from math import isfinite
from numbers import Integral, Real
from types import MappingProxyType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .ui import ChoiceParameter, FileParameter, TextParameter


BASELINE_SLOT = "processing.baseline"
Scalar = int | float | str | bool


def _finite_real(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError(f"{label} must contain finite real numbers.")
    try:
        converted = float(value)
    except OverflowError as exc:
        raise ValueError(f"{label} must contain finite real numbers.") from exc
    if not isfinite(converted):
        raise ValueError(f"{label} must contain finite real numbers.")
    return converted


def _vector(values: Iterable[float], label: str) -> tuple[float, ...]:
    if isinstance(values, (Mapping, Set)):
        raise ValueError(f"{label} must be an ordered one-dimensional sequence.")
    try:
        vector = tuple(_finite_real(item, label) for item in values)
    except TypeError as exc:
        raise ValueError(f"{label} must be a one-dimensional sequence.") from exc
    if not vector:
        raise ValueError(f"{label} must not be empty.")
    return vector


@dataclass(frozen=True, slots=True)
class SpectrumView:
    x: tuple[float, ...]
    y: tuple[float, ...]
    x_unit: str
    y_unit: str

    def __post_init__(self) -> None:
        x = _vector(self.x, "Spectrum x")
        y = _vector(self.y, "Spectrum y")
        if len(x) != len(y):
            raise ValueError("Spectrum x and y must be paired.")
        if not isinstance(self.x_unit, str) or not isinstance(self.y_unit, str):
            raise ValueError("Spectrum units must be text.")
        object.__setattr__(self, "x", x)
        object.__setattr__(self, "y", y)


@dataclass(frozen=True, slots=True)
class MethodRef:
    plugin_id: str
    contribution_id: str
    version: str
    digest: str | None
    contract_version: int = 1


@dataclass(frozen=True, slots=True)
class ParameterSpec:
    id: str
    label: str
    kind: str
    default: int | float
    minimum: int | float
    maximum: int | float
    step: int | float
    odd_only: bool = False

    def __post_init__(self) -> None:
        if not self.id or not self.label or self.kind not in {"integer", "number"}:
            raise ValueError("Each numeric parameter needs an ID, label and supported kind.")
        if self.odd_only and self.kind != "integer":
            raise ValueError("Only integer parameters can require odd values.")
        minimum = self._number(self.minimum)
        maximum = self._number(self.maximum)
        if minimum > maximum or self._number(self.step) <= 0:
            raise ValueError(f"{self.id}: invalid bounds or step.")
        self.normalize(self.default)

    def _number(self, value: object) -> int | float:
        number = _finite_real(value, self.id)
        if self.kind == "number":
            return number
        if not isinstance(value, Integral):
            raise ValueError(f"{self.id}: expected an integer.")
        return int(value)

    def normalize(self, value: object) -> int | float:
        number = self._number(value)
        if not self.minimum <= number <= self.maximum:
            raise ValueError(f"{self.id}: value is outside the declared range.")
        if self.odd_only and number % 2 == 0:
            raise ValueError(f"{self.id}: expected an odd integer.")
        return number


def normalize_parameters(
    specs: Iterable[ParameterSpec | ChoiceParameter | FileParameter | TextParameter], values: Mapping[str, object],
) -> dict[str, Scalar]:
    declared = tuple(specs)
    ids = {spec.id for spec in declared}
    if len(ids) != len(declared) or set(values) - ids:
        raise ValueError("Duplicate parameter definition or unknown parameter.")
    return {spec.id: spec.normalize(values.get(spec.id, spec.default)) for spec in declared}


@dataclass(frozen=True, slots=True)
class BaselineEstimate:
    """Actual implementation and dependency version, distinct from the method release."""

    baseline: tuple[float, ...]
    backend: str
    backend_version: str | None = None
    effective_parameters: Mapping[str, Scalar] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.backend, str) or not self.backend.strip():
            raise ValueError("A baseline estimate must identify its actual backend.")
        if self.backend_version is not None and not isinstance(self.backend_version, str):
            raise ValueError("Backend version must be text or unknown.")
        object.__setattr__(self, "baseline", _vector(self.baseline, "Baseline"))
        parameters = dict(self.effective_parameters)
        for key, value in parameters.items():
            if not isinstance(key, str):
                raise ValueError("Effective parameter keys must be text.")
            if not isinstance(value, (str, bool)):
                parameters[key] = int(value) if isinstance(value, Integral) else _finite_real(value, key)
        if isinstance(self.warnings, str):
            raise ValueError("Warnings must be a sequence of messages.")
        warnings = tuple(self.warnings)
        if any(not isinstance(message, str) for message in warnings):
            raise ValueError("Warning messages must be text.")
        object.__setattr__(self, "effective_parameters", MappingProxyType(parameters))
        object.__setattr__(self, "warnings", warnings)


@dataclass(frozen=True, slots=True)
class BackgroundResult:
    input: SpectrumView
    estimate: BaselineEstimate
    corrected: tuple[float, ...] = field(init=False)

    def __post_init__(self) -> None:
        if len(self.input.y) != len(self.estimate.baseline):
            raise ValueError("Baseline length does not match the spectrum.")
        corrected = (value - baseline for value, baseline in zip(self.input.y, self.estimate.baseline, strict=True))
        object.__setattr__(self, "corrected", _vector(corrected, "Corrected spectrum"))


def build_background_result(view: SpectrumView, estimate: BaselineEstimate) -> BackgroundResult:
    return BackgroundResult(view, estimate)
