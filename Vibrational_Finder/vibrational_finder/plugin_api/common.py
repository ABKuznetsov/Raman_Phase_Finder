"""Shared data and compute context for the proposed Raman slot contracts."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Protocol, TypeAlias

from .background import Scalar


Parameters: TypeAlias = Mapping[str, Scalar]
"""Named scalar parameters; the host passes a detached, read-only mapping."""


def freeze_parameters(values: Parameters) -> Parameters:
    """Make a read-only copy of a validated scalar mapping."""
    return MappingProxyType(dict(values))


class ComputeContext(Protocol):
    """Cooperative progress/cancellation only; no project or GUI access."""

    def is_cancelled(self) -> bool: ...

    def report_progress(self, completed: int, total: int | None = None, message: str = "") -> None:
        """Report units of work done; total=None denotes indeterminate progress."""
        ...


@dataclass(frozen=True, slots=True)
class ArtifactRef:
    """Opaque handle to a typed artifact, resolved only by its host."""

    kind: str
    id: str


@dataclass(frozen=True, slots=True)
class BandView:
    """A band on the enclosing axis; width is FWHM, unknown values are None."""

    position: float
    intensity: float | None = None
    width: float | None = None
    mode: str | None = None
    vibration: str | None = None
    uncertainty: float | None = None  # position uncertainty in axis units
    prominence: float | None = None
    confidence: float | None = None
