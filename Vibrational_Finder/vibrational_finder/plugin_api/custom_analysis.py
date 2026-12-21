"""Typed contracts for scientific artifact transformations."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import re
from typing import Protocol

from .artifacts import ArtifactPayload


CUSTOM_SLOT = "analysis.custom"
CUSTOM_KINDS = frozenset({"spectrum", "bands", "scalar", "table"})
MAX_CUSTOM_INPUTS = 8
MAX_CUSTOM_OUTPUTS = 8
CUSTOM_INPUT_NAME = re.compile(r"[a-z][a-z0-9_]{0,47}")
CUSTOM_OUTPUT_NAME = CUSTOM_INPUT_NAME


def _port_label(name: str, label: str, kind: str, direction: str) -> str:
    if not isinstance(name, str) or not CUSTOM_INPUT_NAME.fullmatch(name):
        raise ValueError(f"A custom {direction} name must be a lowercase ASCII identifier.")
    if not isinstance(label, str) or not 0 < len(label.strip()) <= 120:
        raise ValueError(f"A custom {direction} needs a label of up to 120 characters.")
    if not isinstance(kind, str) or kind not in CUSTOM_KINDS:
        raise ValueError(f"A custom {direction} needs a supported artifact kind.")
    return label.strip()


@dataclass(frozen=True, slots=True)
class CustomInputPort:
    """One required named input with a fixed scientific artifact kind."""

    name: str
    label: str
    kind: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "label", _port_label(self.name, self.label, self.kind, "input"))


@dataclass(frozen=True, slots=True)
class CustomOutputPort:
    """One required named output with a fixed scientific artifact kind."""

    name: str
    label: str
    kind: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "label", _port_label(self.name, self.label, self.kind, "output"))


class CustomAnalysisProvider(Protocol):
    """Transform one detached payload into one payload of the declared kind.

    The host owns the artifact identity, provenance, method selection and save.
    This describes the typed boundary, not the worker's JSON representation.
    """

    def __call__(self, value: ArtifactPayload, parameters: Mapping[str, int | float]) -> ArtifactPayload: ...


class NamedCustomAnalysisProvider(Protocol):
    """Transform required named inputs into all of the declared named outputs.

    The host owns artifact identity, provenance, method selection and save.
    This describes the typed boundary, not the worker's JSON representation.
    """

    def __call__(
        self, inputs: Mapping[str, ArtifactPayload], parameters: Mapping[str, int | float],
    ) -> Mapping[str, ArtifactPayload]: ...
