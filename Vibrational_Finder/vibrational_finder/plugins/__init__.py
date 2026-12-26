"""V1 Raman plugin registration API. Loading a package is an explicit host action."""

from __future__ import annotations

from collections.abc import Mapping
from copy import copy
from dataclasses import dataclass, field
from functools import lru_cache
from importlib import import_module
from pkgutil import iter_modules
import re
from types import MappingProxyType
from typing import Any, TYPE_CHECKING

from vibrational_finder.plugin_api.data import (
    EXPORT_FORMAT_SLOT, IMPORTER_SLOT, REFERENCE_CODEC_SLOT, REFERENCE_SOURCE_SLOT, ReferenceCodec,
)
from vibrational_finder.plugin_api.processing import PEAK_SHAPE_SLOT

if TYPE_CHECKING:
    from vibrational_finder.plugins.installed_loader import PluginLoadIssue
    from vibrational_finder.plugins.permissions import ReleaseIdentity


SOURCE = "reference_source"
PEAK_SHAPE = "peak_shape"
API_VERSION = 1
_RESERVED_SOURCE_NAMES = frozenset({"rruff", "rod", "user library", "project references"})
_SOURCE_SLOTS = frozenset({SOURCE, REFERENCE_SOURCE_SLOT})
_CODEC_SUFFIX = re.compile(r"\.[a-z0-9][a-z0-9_-]{0,15}")
_RESERVED_CODEC_SUFFIXES = frozenset({".rref", ".json", ".vsref", ".scp", ".rpff"})
_RESERVED_CODEC_IDS = frozenset({"rref", "json"})
_DATA_FORMAT_SLOTS = frozenset({IMPORTER_SLOT, EXPORT_FORMAT_SLOT})
_RESERVED_DATA_SUFFIXES = frozenset({".scp", ".rpff", ".rref", ".vsref"})


@dataclass(frozen=True, slots=True)
class Contribution:
    slot: str
    id: str
    label: str
    implementation: Any
    options: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "options", MappingProxyType(dict(self.options)))


@dataclass(frozen=True, slots=True)
class Plugin:
    id: str
    version: str
    contributions: tuple[Contribution, ...]
    api_version: int = API_VERSION


@dataclass(frozen=True, slots=True)
class RegisteredContribution:
    plugin_id: str
    plugin_version: str
    contribution: Contribution
    release: ReleaseIdentity | None = None
    requested_access: tuple[str, ...] = ()


class PluginRegistry:
    def __init__(self) -> None:
        self._plugins: dict[str, Plugin] = {}
        self._contributions: dict[tuple[str, str], RegisteredContribution] = {}
        self._peak_history: dict[tuple[str, str], RegisteredContribution] = {}

    def register(
        self, plugin: Plugin, *, release: ReleaseIdentity | None = None,
        requested_access: Mapping[tuple[str, str], tuple[str, ...]] | None = None,
    ) -> None:
        self._install(plugin, replace_existing=False, release=release, requested_access=requested_access)

    def with_live_release(
        self, plugin: Plugin, *, release: ReleaseIdentity | None = None,
        requested_access: Mapping[tuple[str, str], tuple[str, ...]] | None = None,
        interchangeable_slots: frozenset[str] = frozenset(),
    ) -> PluginRegistry:
        candidate = copy(self)
        candidate._install(
            plugin, replace_existing=True, release=release, requested_access=requested_access,
            interchangeable_slots=interchangeable_slots,
        )
        return candidate

    def adopt_live_release(self, candidate: PluginRegistry) -> None:
        self._peak_history = candidate._peak_history
        self._contributions = candidate._contributions
        self._plugins = candidate._plugins

    def _install(
        self, plugin: Plugin, *, replace_existing: bool, release: ReleaseIdentity | None,
        requested_access: Mapping[tuple[str, str], tuple[str, ...]] | None,
        interchangeable_slots: frozenset[str] = frozenset(),
    ) -> None:
        if plugin.api_version != API_VERSION:
            raise ValueError(f"{plugin.id}: unsupported plugin API {plugin.api_version}")
        previous = self._plugins.get(plugin.id)
        if not plugin.id or not plugin.version or (previous is not None and not replace_existing):
            raise ValueError(f"{plugin.id}: missing version or duplicate plugin ID")
        if previous is not None:
            before = {item.slot for item in previous.contributions}
            after = {item.slot for item in plugin.contributions}
            if before != after and not (before | after) <= interchangeable_slots:
                raise ValueError(f"{plugin.id}: live updates cannot change the active plugin type")
        retained = {key: entry for key, entry in self._contributions.items() if entry.plugin_id != plugin.id}
        peak_history = self._peak_history.copy()
        additions: dict[tuple[str, str], RegisteredContribution] = {}
        access = requested_access if requested_access is not None else {}
        source_labels = _RESERVED_SOURCE_NAMES | {
            entry.contribution.label.strip().casefold()
            for (kind, _), entry in retained.items() if kind in _SOURCE_SLOTS
        }
        codec_ids = set(_RESERVED_CODEC_IDS) | {
            ident.casefold() for kind, ident in retained if kind == REFERENCE_CODEC_SLOT
        }
        codec_suffixes = set(_RESERVED_CODEC_SUFFIXES) | {
            entry.contribution.implementation.suffix.casefold()
            for (kind, _), entry in retained.items() if kind == REFERENCE_CODEC_SLOT
        }
        data_suffixes = {
            (kind, entry.contribution.options["suffix"])
            for (kind, _), entry in retained.items() if kind in _DATA_FORMAT_SLOTS
        }
        for item in plugin.contributions:
            key = (item.slot, item.id)
            if not all((*key, item.label)) or key in retained or key in additions:
                raise ValueError(f"{plugin.id}: invalid or duplicate contribution {key}")
            if item.slot in _SOURCE_SLOTS:
                if not isinstance(item.label, str):
                    raise ValueError(f"{plugin.id}: source names must be text")
                label = item.label.strip().casefold()
                implements_source = (
                    callable(item.implementation) if item.slot == SOURCE else
                    all(callable(getattr(item.implementation, method, None)) for method in ("search", "fetch"))
                )
                safe_typed_label = item.slot == SOURCE or (len(item.label) <= 120 and item.label.isprintable())
                if label in source_labels or not label or not implements_source or not safe_typed_label:
                    raise ValueError(f"{plugin.id}: invalid or duplicate source name {item.label!r}")
                source_labels = source_labels | {label}
            elif item.slot == PEAK_SHAPE:
                from vibrational_finder.plugins.peak_shapes import PeakShape

                if not isinstance(item.implementation, PeakShape):
                    raise ValueError(f"{plugin.id}: invalid peak shape {item.id!r}")
                historic = peak_history.get((item.id, plugin.version))
                if historic is not None and historic.plugin_id != plugin.id:
                    raise ValueError(f"{plugin.id}: peak shape version already belongs to {historic.plugin_id}")
            elif item.slot == PEAK_SHAPE_SLOT:
                if (
                    not isinstance(item.id, str) or not item.id.strip() or item.id != item.id.strip()
                    or not isinstance(item.label, str) or not item.label.strip() or not item.label.isprintable()
                    or not callable(item.implementation)
                ):
                    raise ValueError(f"{plugin.id}: invalid typed peak-shape provider {item.id!r}")
            elif item.slot == REFERENCE_CODEC_SLOT:
                codec = item.implementation
                if (
                    not isinstance(codec, ReferenceCodec)
                    or (codec.decode is None and codec.encode is None)
                    or any(direction is not None and not callable(direction) for direction in (codec.decode, codec.encode))
                ):
                    raise ValueError(f"{plugin.id}: invalid reference codec provider")
                if (
                    not isinstance(item.id, str) or not item.id.strip()
                    or item.id != item.id.strip() or item.id.casefold() in codec_ids
                ):
                    raise ValueError(f"{plugin.id}: invalid, duplicate or reserved reference format ID")
                if not isinstance(item.label, str) or not item.label.strip():
                    raise ValueError(f"{plugin.id}: reference formats require a display label")
                suffix = codec.suffix
                if not isinstance(suffix, str) or not _CODEC_SUFFIX.fullmatch(suffix) or suffix.casefold() in codec_suffixes:
                    raise ValueError(f"{plugin.id}: invalid, duplicate or reserved reference file suffix")
                codec_ids.add(item.id.casefold())
                codec_suffixes.add(suffix.casefold())
            elif item.slot in _DATA_FORMAT_SLOTS:
                suffix = item.options.get("suffix")
                if (
                    not isinstance(item.id, str) or not item.id.strip() or item.id != item.id.strip()
                    or not isinstance(item.label, str) or not item.label.strip() or not callable(item.implementation)
                    or not isinstance(suffix, str) or not _CODEC_SUFFIX.fullmatch(suffix)
                    or suffix in _RESERVED_DATA_SUFFIXES or (item.slot, suffix) in data_suffixes
                ):
                    raise ValueError(f"{plugin.id}: invalid or duplicate data format {item.id!r}")
                data_suffixes.add((item.slot, suffix))
            additions[key] = RegisteredContribution(plugin.id, plugin.version, item, release, tuple(access.get(key, ())))
            if item.slot == PEAK_SHAPE:
                peak_history[item.id, plugin.version] = additions[key]
        self._peak_history = peak_history
        self._contributions = retained | additions
        self._plugins = self._plugins | {plugin.id: plugin}

    def contributions(self, slot: str) -> tuple[RegisteredContribution, ...]:
        return tuple(entry for (kind, _), entry in self._contributions.items() if kind == slot)

    def resolve(self, slot: str, identifier: str, *, version: str | None = None) -> RegisteredContribution:
        if slot == PEAK_SHAPE and version is not None:
            return self._peak_history[identifier, version]
        return self._contributions[slot, identifier]

    def installed_version(self, plugin_id: str) -> str | None:
        plugin = self._plugins.get(plugin_id)
        return plugin.version if plugin is not None else None


@lru_cache(maxsize=1)
def _session():
    from vibrational_finder.core.app_paths import app_data_root
    from vibrational_finder.plugins import bundled
    from vibrational_finder.plugins.installed_loader import PluginSession
    from vibrational_finder.plugins.package_store import PluginStore

    registry = PluginRegistry()
    for package in sorted(iter_modules(bundled.__path__), key=lambda item: item.name):
        if package.ispkg:
            module = import_module(f"{bundled.__name__}.{package.name}")
            registry.register(module.PLUGIN)
    return PluginSession(PluginStore(app_data_root() / "plugins"), registry)


def search_providers(registry=None):
    """Read trusted contributions without starting the desktop from a search worker."""
    from vibrational_finder.plugin_api.search import providers
    from vibrational_finder.plugins.installed_loader import approved_contribution, enabled_plugin_ids

    session = _session()
    def active(entry):
        return entry.release is None or approved_contribution(
            entry, session.store, enabled_plugin_ids(session.store))

    return providers(registry or session.registry, active)


def prepare_desktop_plugins():
    """Register project readers and numerical methods before opening any documents."""
    session = _session()
    session.start(defer_ui=True)
    return session


def plugin_session() -> tuple[PluginRegistry, tuple[PluginLoadIssue, ...]]:
    session = _session()
    session.start()
    return session.registry, session.issues


plugin_session.cache_clear = _session.cache_clear


def get_registry() -> PluginRegistry:
    return plugin_session()[0]
