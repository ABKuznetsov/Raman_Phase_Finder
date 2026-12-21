"""Content identity independent of storage, domain, and access policy."""

from __future__ import annotations

from dataclasses import dataclass
import re


_PROFILE = re.compile(r"[a-z][a-z0-9._-]{0,63}")
_SHA256 = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True, slots=True)
class ContentFingerprint:
    """SHA-256 of content under one named encoding profile.

    Compare both fields. This value does not resolve an object, validate the
    content it names, or grant access to data.
    """

    profile: str
    sha256: str

    def __post_init__(self) -> None:
        if type(self.profile) is not str or not _PROFILE.fullmatch(self.profile):
            raise ValueError("Invalid content fingerprint profile name.")
        if type(self.sha256) is not str or not _SHA256.fullmatch(self.sha256):
            raise ValueError("A content fingerprint must be a lowercase SHA-256 digest.")

    @property
    def raw_sha256(self) -> bytes:
        return bytes.fromhex(self.sha256)
