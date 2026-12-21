"""Identity recorded for a plugin release, without loading or authorizing it."""

from __future__ import annotations

from dataclasses import dataclass
import re


@dataclass(frozen=True, slots=True)
class ReleaseIdentity:
    plugin_id: str
    version: str
    digest: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.plugin_id, str)
            or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", self.plugin_id)
            or not isinstance(self.version, str)
            or not re.fullmatch(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}(?:-[a-zA-Z0-9-]{1,30})?", self.version)
            or not isinstance(self.digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", self.digest)
        ):
            raise ValueError("Invalid plugin release identity.")

    @property
    def key(self) -> str:
        return f"{self.plugin_id}:{self.version}:{self.digest}"
