"""Versioned scientific payload identity, independent of project file encoders."""

from __future__ import annotations

from hashlib import sha256
from struct import pack

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.plugin_api.artifacts import ReferenceSetResult
from vibrational_finder.plugin_api.background import SpectrumView
from vibrational_finder.plugin_api.data_access import ArtifactDigest, REFERENCE_POSITION_UNIT


_SPECTRUM_PROFILE = "spectrum-content-v1"
_REFERENCE_SET_PROFILE = "reference-set-content-v1"
_CHUNK_POINTS = 1024


def _text(value: str) -> bytes:
    encoded = value.encode("utf-8")
    return pack("<Q", len(encoded)) + encoded


def _optional_number(value: float | None) -> bytes:
    return b"\x00" if value is None else pack("<Bd", 1, value)


def _optional_text(value: str | None) -> bytes:
    return b"\x00" if value is None else b"\x01" + _text(value)


def spectrum_content_digest(spectrum: SpectrumView) -> ArtifactDigest:
    digest = sha256(_SPECTRUM_PROFILE.encode("ascii") + b"\x00")
    digest.update(_text(spectrum.x_unit))
    digest.update(_text(spectrum.y_unit))
    digest.update(pack("<Q", len(spectrum.x)))
    for axis in (spectrum.x, spectrum.y):
        for start in range(0, len(axis), _CHUNK_POINTS):
            checkpoint()
            values = axis[start:start + _CHUNK_POINTS]
            digest.update(pack(f"<{len(values)}d", *values))
    return ArtifactDigest(_SPECTRUM_PROFILE, digest.hexdigest())


def reference_set_content_digest(saved: ReferenceSetResult) -> ArtifactDigest:
    digest = sha256(_REFERENCE_SET_PROFILE.encode("ascii") + b"\x00")
    digest.update(_text(REFERENCE_POSITION_UNIT))
    digest.update(pack("<Q", len(saved.references)))
    for reference in saved.references:
        checkpoint()
        for value in (reference.key.source_id, reference.key.entry_id, reference.name, reference.formula):
            digest.update(_text(value))
        digest.update(pack("<Q", len(reference.bands)))
        for band in reference.bands:
            digest.update(pack("<d", band.position))
            digest.update(_optional_number(band.intensity))
            digest.update(_optional_number(band.width))
            digest.update(_optional_text(band.mode))
            digest.update(_optional_text(band.vibration))
            digest.update(_optional_number(band.uncertainty))
            digest.update(_optional_number(band.prominence))
            digest.update(_optional_number(band.confidence))
    return ArtifactDigest(_REFERENCE_SET_PROFILE, digest.hexdigest())
