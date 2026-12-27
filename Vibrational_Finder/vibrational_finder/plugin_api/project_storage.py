"""Publish standard project objects first. Only plugin-specific data belongs in put()."""
from __future__ import annotations
from dataclasses import dataclass
import json
from typing import Iterable, Protocol, TYPE_CHECKING

if TYPE_CHECKING:
    from .artifacts import ArtifactPayload
    from .common import ArtifactRef, Parameters

PROJECT_READ = "data.project.plugin.read"
PROJECT_WRITE = "data.project.plugin.write"
PROJECT_PUBLISH = "data.project.results.publish"
PROJECT_SCOPES = (PROJECT_READ, PROJECT_WRITE, PROJECT_PUBLISH)
BLOCK_BYTES = 1 << 20


@dataclass(frozen=True, slots=True)
class ProjectAsset:
    plugin_id: str
    name: str
    format_id: str
    schema_version: int
    plugin_version: str
    metadata_json: str
    size: int
    sha256: str

    @property
    def metadata(self):
        return json.loads(self.metadata_json)


class ProjectStorage(Protocol):
    """Owner is determined by the host. A callback only sees its own namespace."""

    def publish(self, title: str, payload: ArtifactPayload, *, inputs: Iterable[ArtifactRef] = (),
                parameters: Parameters | None = None, link_selected: bool = False) -> ArtifactRef:
        """Stage a result. link_selected records the selected trace ID and input digest with its read grant."""
        ...

    def publish_map(self, name: str, blocks: Iterable[bytes], *, axis: Iterable[float],
                    pitch: tuple[float, float] | None = None) -> str:
        """Stage a standard Raman map from an NPY stream (Y, X, shift). Return its ID."""
        ...

    def list(self) -> tuple[ProjectAsset, ...]: ...

    def read(self, name: str, offset: int, size: int) -> bytes:
        """Read up to one MiB at a time, including unaligned intervals."""
        ...

    def put(self, name: str, blocks: Iterable[bytes], *, format_id: str, schema_version: int,
            metadata: dict | None = None) -> ProjectAsset:
        """Stage only data with no standard representation. The host publishes successful actions atomically."""
        ...

    def remove(self, name: str) -> None: ...


def result_group(result):
    """Linked results opt into nested display with a stable batch ID and title."""
    batch = result.parameters.get("tree_group")
    title = result.parameters.get("tree_title")
    if result.source_spectrum_id and all(
            isinstance(s,str) and s.strip() and s.isprintable() and len(s)<=100 for s in (batch,title)):
        return result.source_spectrum_id, result.method.plugin_id, batch, title
