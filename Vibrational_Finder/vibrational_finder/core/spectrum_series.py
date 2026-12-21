"""Immutable scientific series metadata, independent of application access."""

from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
from struct import pack
from typing import ClassVar

from .content_identity import ContentFingerprint

_MAX_POINT_COUNT = (1 << 64) - 1
_MAX_UNIT_LENGTH = 128


def _encoded_text(text: str) -> bytes:
    value = text.encode("utf-8")
    return pack("<Q", len(value)) + value


def _validate_unit(unit: str) -> None:
    if type(unit) is not str or len(unit) > _MAX_UNIT_LENGTH or "\x00" in unit:
        raise ValueError("A spectrum unit must be short text without a null character.")
    try:
        unit.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("A spectrum unit must be valid Unicode text.") from exc


@dataclass(frozen=True, slots=True)
class SpectrumSeriesMember:
    """One already fingerprinted spectrum with its original shape and units."""

    point_count: int
    x_unit: str
    y_unit: str
    content_profile: str
    content_sha256: str
    fingerprint: ContentFingerprint = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if type(self.point_count) is not int or not 1 <= self.point_count <= _MAX_POINT_COUNT:
            raise ValueError("A spectrum must have a positive unsigned 64-bit point count.")
        _validate_unit(self.x_unit)
        _validate_unit(self.y_unit)
        fingerprint = ContentFingerprint(self.content_profile, self.content_sha256)
        object.__setattr__(self, "fingerprint", fingerprint)

    @property
    def shape(self) -> tuple[int]:
        return (self.point_count,)


@dataclass(frozen=True, slots=True)
class SpectrumSeries:
    """Ordered member descriptions without a common grid or copied samples."""

    digest_profile: ClassVar[str] = "spectrum-series-content-v1"

    members: tuple[SpectrumSeriesMember, ...]
    content_sha256: str = field(init=False)
    fingerprint: ContentFingerprint = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if (type(self.members) is not tuple or not self.members
                or any(type(member) is not SpectrumSeriesMember for member in self.members)):
            raise ValueError("A spectrum series needs a nonempty tuple of spectrum members.")
        digest = sha256(self.digest_profile.encode("ascii") + b"\x00")
        digest.update(pack("<Q", len(self.members)))
        for member in self.members:
            digest.update(pack("<Q", member.point_count))
            digest.update(_encoded_text(member.x_unit))
            digest.update(_encoded_text(member.y_unit))
            digest.update(_encoded_text(member.fingerprint.profile))
            digest.update(member.fingerprint.raw_sha256)
        fingerprint = ContentFingerprint(self.digest_profile, digest.hexdigest())
        object.__setattr__(self, "content_sha256", fingerprint.sha256)
        object.__setattr__(self, "fingerprint", fingerprint)

    @property
    def member_count(self) -> int:
        return len(self.members)

    @property
    def sample_counts(self) -> tuple[int, ...]:
        return tuple(member.point_count for member in self.members)
