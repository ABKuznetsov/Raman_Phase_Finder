from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Mapping

from vibrational_finder.plugin_api.background import SpectrumView
from vibrational_finder.plugin_host.background_history import MaterializedBackground
from vibrational_finder.plugin_host.smoothing_history import MaterializedSmoothing


MATERIALIZED_BACKGROUND_OPERATION = "materialized_background"
MATERIALIZED_SMOOTHING_OPERATION = "materialized_smoothing"
MAX_PLUGIN_CHECKPOINTS = 50


def _frozen_value(value: object) -> object:
    if isinstance(value, Mapping):
        return MappingProxyType({str(key): _frozen_value(item) for key, item in value.items()})
    if isinstance(value, list | tuple):
        return tuple(_frozen_value(item) for item in value)
    return deepcopy(value)


def mutable_processing_value(value: object) -> object:
    """Return a JSON-ready copy of a recursively frozen processing value."""
    if isinstance(value, Mapping):
        return {str(key): mutable_processing_value(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [mutable_processing_value(item) for item in value]
    return deepcopy(value)


@dataclass(frozen=True, slots=True)
class ProcessingOperation:
    kind: str
    parameters: Mapping[str, object] = field(default_factory=dict)
    materialized_background: MaterializedBackground | None = None
    materialized_smoothing: MaterializedSmoothing | None = None
    output: SpectrumView | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        kind = str(self.kind).strip().lower()
        parameters = dict(self.parameters)
        background = self.materialized_background
        if kind == MATERIALIZED_BACKGROUND_OPERATION:
            if not isinstance(background, MaterializedBackground):
                raise ValueError("A materialized background operation needs a saved result.")
            if parameters and parameters != background.parameters:
                raise ValueError("Processing parameters do not match the saved background result.")
            parameters = dict(background.parameters)
        elif background is not None:
            raise ValueError("Only a materialized background operation can carry a saved result.")
        smoothing = self.materialized_smoothing
        if kind == MATERIALIZED_SMOOTHING_OPERATION:
            if not isinstance(smoothing, MaterializedSmoothing):
                raise ValueError("A materialized smoothing operation needs a saved result.")
            if parameters and parameters != smoothing.parameters:
                raise ValueError("Processing parameters do not match the saved smoothing result.")
            parameters = dict(smoothing.parameters)
        elif smoothing is not None:
            raise ValueError("Only a materialized smoothing operation can carry a saved result.")
        if self.output is not None and (not isinstance(self.output, SpectrumView) or self.materialized is not None):
            raise ValueError("Invalid processing output.")
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "parameters", _frozen_value(parameters))

    @property
    def materialized(self) -> MaterializedBackground | MaterializedSmoothing | None:
        return self.materialized_background or self.materialized_smoothing

    @property
    def materialized_samples(self) -> tuple[SpectrumView, tuple[float, ...]] | None:
        """Exact checkpoint input and replacement ordinates for replay and Undo."""
        if self.materialized_background is not None:
            result = self.materialized_background.background_result
            return result.input, result.corrected
        if self.materialized_smoothing is not None:
            return self.materialized_smoothing.input, self.materialized_smoothing.result.y
        return None

    @property
    def saved_samples(self):
        if self.output is not None:
            return self.output, self.output.y
        return self.materialized_samples

    def __deepcopy__(self, _memo: dict[int, object]) -> "ProcessingOperation":
        return self


@dataclass(slots=True)
class SpectrumProcessingState:
    operations: list[ProcessingOperation] = field(default_factory=list)
    revision: int = 0
    # Forward order, starting with the next step that Redo will restore.
    redo: tuple[ProcessingOperation, ...] = ()

    def __post_init__(self) -> None:
        self.operations = list(self.operations)
        self.redo = tuple(self.redo)
        self.revision = int(self.revision)
        if self.revision < 0:
            raise ValueError("Processing revision cannot be negative.")


def recipe_checkpoint(operations):
    """Return the last saved trace and the operations still to replay."""
    for index in range(len(operations) - 1, -1, -1):
        if (samples := operations[index].saved_samples) is not None:
            return samples, operations[index + 1:]
    return None, operations
