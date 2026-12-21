"""Read-only, bounded access to saved spectra and reference sets."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from .artifacts import ReferenceLines
from .common import ArtifactRef


DATA_SPECTRUM_BLOCK_READ = "data.spectrum.block.read"
DATA_REFERENCE_SET_READ = "data.reference_set.read"
MAX_SPECTRUM_BLOCK_POINTS = 4096
MAX_REFERENCE_SET_BLOCK_CARDS = 16
MAX_REFERENCE_SET_BLOCK_LINES = 4096
REFERENCE_POSITION_UNIT = "cm⁻¹"


@dataclass(frozen=True, slots=True)
class SpectrumDescriptor:
    """The number of paired samples and their units, without sample data."""

    ref: ArtifactRef
    point_count: int
    x_unit: str
    y_unit: str

    @property
    def shape(self) -> tuple[int]:
        """One intensity vector with an explicit paired x coordinate per sample."""
        return (self.point_count,)


@dataclass(frozen=True, slots=True)
class SpectrumBlock:
    """Paired samples in the spectrum's original order and units."""

    ref: ArtifactRef
    start: int
    stop: int
    x: tuple[float, ...]
    y: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class ReferenceSetDescriptor:
    """Counts and position unit of one saved set, without line data."""

    ref: ArtifactRef
    reference_count: int
    line_count: int
    x_unit: str


@dataclass(frozen=True, slots=True)
class ReferenceSetBlock:
    """Saved cards and their unshifted lines, in captured order."""

    ref: ArtifactRef
    start: int
    stop: int
    references: tuple[ReferenceLines, ...]


@dataclass(frozen=True, slots=True)
class ArtifactDigest:
    """SHA-256 of a saved payload under one versioned encoding profile."""

    profile: str
    sha256: str


class DataAccess(Protocol):
    """Read saved artifacts within the requesting action's payload grants.

    The service is only valid during the callback that received it. Limits
    are shared by all callbacks in the action run.
    """

    def describe(self, ref: ArtifactRef) -> SpectrumDescriptor: ...

    def read_block(self, ref: ArtifactRef, start: int, stop: int) -> SpectrumBlock:
        """Read at most 4096 pairs in the nonempty, zero-based interval [start, stop).

        Offsets are sample indices, not x coordinates, even on nonuniform or
        descending axes. Axis and intensity values are not resampled or converted.
        """
        ...

    def describe_reference_set(self, ref: ArtifactRef) -> ReferenceSetDescriptor: ...

    def read_reference_block(self, ref: ArtifactRef, start: int, stop: int) -> ReferenceSetBlock:
        """Read whole cards at indices [start, stop), up to 16 cards and 4,096 lines.

        Offsets refer to the captured order, not line positions or a live database.
        """
        ...

    def content_digest(self, ref: ArtifactRef) -> ArtifactDigest:
        """Identify saved spectrum or reference-set content under its read grant."""
        ...
