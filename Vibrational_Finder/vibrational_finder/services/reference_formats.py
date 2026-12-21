"""Reference-file choices for a desktop dialog, pinned to active codec releases."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
import re

from vibrational_finder.cancellation import JobCancelled
from vibrational_finder.core.app_paths import app_data_root
from vibrational_finder.core.models import SignalKind
from vibrational_finder.models import spectrum_kind
from vibrational_finder.plugin_api.data import REFERENCE_CODEC_SLOT, ReferenceCodec, ReferenceFormatInfo
from vibrational_finder.plugins import PluginRegistry, RegisteredContribution, get_registry
from vibrational_finder.plugins.package_store import PluginStore
from vibrational_finder.plugins.permissions import PermissionStore, TRUSTED_PYTHON
from vibrational_finder.services.reference_card_io import (
    read_reference_card, read_reference_with_codec, write_reference_card, write_reference_with_codec,
)


_NATIVE_FORMATS = (
    ReferenceFormatInfo("rref", "Raman reference", ".rref", True, True),
    ReferenceFormatInfo("json", "Editable reference JSON", ".json", True, True),
    ReferenceFormatInfo("vsref", "Legacy reference card", ".vsref", True, False),
)


def _enabled_plugins(store: PluginStore) -> frozenset[str]:
    try:
        return frozenset(item.id for item in store.installed() if item.enabled)
    except (OSError, ValueError, RecursionError):
        return frozenset()


def _approved(entry: RegisteredContribution, store: PluginStore, enabled: frozenset[str]) -> bool:
    if entry.release is None:
        return True  # Bundled or directly composed by the host.
    return entry.plugin_id in enabled and PermissionStore(store.root).allowed(entry.release, TRUSTED_PYTHON)


@dataclass(frozen=True, slots=True)
class ReferenceFileFormat:
    info: ReferenceFormatInfo
    entry: RegisteredContribution | None = None
    _registry: PluginRegistry | None = field(default=None, repr=False)
    _store: PluginStore | None = field(default=None, repr=False)

    @property
    def file_filter(self) -> str:
        # A contributed title is a label, never part of a glob or filter separator.
        label = " ".join(re.sub(r"[;()*?\[\]]", " ", self.info.label).split())[:80]
        return f"{label or 'Reference card'} (*{self.info.suffix})"

    def _active_codec(self) -> ReferenceCodec:
        entry, registry, store = self.entry, self._registry, self._store
        if (entry is None or registry is None or store is None
                or not any(item is entry for item in registry.contributions(REFERENCE_CODEC_SLOT))
                or not _approved(entry, store, _enabled_plugins(store))):
            raise ValueError("This reference format is no longer active. Reopen the file dialog.")
        return entry.contribution.implementation

    def _convert(self, content: bytes, *, exporting: bool) -> bytes:
        codec = self._active_codec()
        operation: Callable[[bytes], bytes] | None = codec.encode if exporting else codec.decode
        if operation is None:
            raise ValueError("This reference format does not support the requested operation.")
        try:
            result = operation(content)
        except JobCancelled:
            raise
        except (Exception, SystemExit) as exc:
            action = "export" if exporting else "import"
            raise ValueError(f"{self.info.label} could not {action} this reference.") from exc
        self._active_codec()
        return result

    def _check_path(self, path: Path, *, exporting: bool) -> None:
        supported = self.info.can_export if exporting else self.info.can_import
        if not supported or path.suffix.lower() != self.info.suffix:
            raise ValueError(f"Choose a supported {self.info.suffix} file for this operation.")

    def read(self, path: Path) -> dict:
        self._check_path(path, exporting=False)
        payload = (read_reference_card(path) if self.entry is None else
                   read_reference_with_codec(path, lambda content: self._convert(content, exporting=False)))
        if spectrum_kind(payload.get("kind") or (payload.get("metadata") or {}).get("method")) is not SignalKind.RAMAN:
            raise ValueError("Only Raman reference cards can be imported.")
        return payload

    def write(self, path: Path, payload: dict, *, overwrite: bool = False) -> Path:
        self._check_path(path, exporting=True)
        if self.entry is None:
            return write_reference_card(path, payload, overwrite=overwrite)
        write_reference_with_codec(path, payload, lambda content: self._convert(content, exporting=True))
        return path


def list_reference_file_formats(
    *, registry: PluginRegistry | None = None, store: PluginStore | None = None,
) -> tuple[ReferenceFileFormat, ...]:
    registry = get_registry() if registry is None else registry
    entries = registry.contributions(REFERENCE_CODEC_SLOT)
    options = tuple(ReferenceFileFormat(info) for info in _NATIVE_FORMATS)
    if not entries:
        return options
    store = PluginStore(app_data_root() / "plugins") if store is None else store
    enabled = _enabled_plugins(store)
    external = []
    for entry in entries:
        if _approved(entry, store, enabled):
            item = entry.contribution
            codec: ReferenceCodec = item.implementation
            info = ReferenceFormatInfo(item.id, item.label, codec.suffix, codec.decode is not None, codec.encode is not None)
            external.append(ReferenceFileFormat(info, entry, registry, store))
    return (*options, *sorted(external, key=lambda item: item.info.suffix))
