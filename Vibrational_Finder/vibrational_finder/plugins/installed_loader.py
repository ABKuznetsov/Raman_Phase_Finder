"""Register installed plugin packages from their verified source bytes."""

from __future__ import annotations

from collections.abc import Callable
from copy import copy
from dataclasses import dataclass, replace
import importlib
import json
from importlib.abc import Loader, MetaPathFinder
from importlib.util import spec_from_loader
from itertools import count
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from threading import RLock
from weakref import finalize

from vibrational_finder.plugin_api.background import ParameterSpec
from vibrational_finder.plugin_api.ui import (
    UI_ACTION_SLOT, UI_MENU_SLOT, UI_PANEL_SLOT, UI_PLOT_LAYER_SLOT, UI_WORKSPACE_SLOT,
    ActionAvailability, ActionBinding, ActionDescriptor, MenuDescriptor, PanelDescriptor, PlotLayerDescriptor,
    WorkspaceDescriptor,
)
from vibrational_finder.plugin_api.workflow import PIPELINE_SLOT, PipelineDefinition
from vibrational_finder.plugins import Contribution, Plugin, PluginRegistry, RegisteredContribution
from vibrational_finder.plugins.loading import LoadObserver, PluginLoadEvent, load_observer
from vibrational_finder.plugins.package_store import (
    ANALYSIS_LIVE_SLOTS, LIVE_PYTHON_ACTIVATIONS, PRESENTATION_LIVE_SLOTS, PYTHON_RUNTIME,
    REFRESH_ANALYSIS_METHODS, REFRESH_PRESENTATION,
    InstalledPlugin, PackageManifest, PluginStore,
    read_installed_manifest, read_installed_package,
)
from vibrational_finder.plugins.permissions import PLACEMENT_PERMISSIONS, PermissionStore, ReleaseIdentity, TRUSTED_PYTHON


_generation = count()
_ANALYSIS_PARAMETER_ID = re.compile(r"[a-zA-Z_][a-zA-Z_0-9]{0,63}")
_INTERCHANGEABLE_SLOTS = {
    REFRESH_PRESENTATION: PRESENTATION_LIVE_SLOTS,
    REFRESH_ANALYSIS_METHODS: ANALYSIS_LIVE_SLOTS,
}
_PRESENTATION_TYPES = {
    UI_ACTION_SLOT: ActionBinding, UI_MENU_SLOT: MenuDescriptor, UI_PANEL_SLOT: PanelDescriptor,
    UI_PLOT_LAYER_SLOT: PlotLayerDescriptor, UI_WORKSPACE_SLOT: WorkspaceDescriptor,
}


@dataclass(frozen=True, slots=True)
class PluginLoadIssue:
    plugin_id: str
    message: str
    permission_denied: bool = False


class _PermissionRequired(Exception):
    pass


def enabled_plugin_ids(store: PluginStore) -> frozenset[str]:
    try:
        return frozenset(item.id for item in store.installed() if item.enabled)
    except (OSError, ValueError, RecursionError):
        return frozenset()


def approved_contribution(entry: RegisteredContribution, store: PluginStore, enabled: frozenset[str]) -> bool:
    """An installed hook stays usable only while its exact release is trusted and enabled."""
    return entry.release is None or (
        entry.plugin_id in enabled and PermissionStore(store.root).allowed(entry.release, TRUSTED_PYTHON)
    )


def approved_peak_shape(entry: RegisteredContribution) -> bool:
    """Pinned shapes can outlive an upgrade, but must still be enabled and trusted."""
    if entry.release is None:
        return True
    from vibrational_finder.core.app_paths import app_data_root

    store = PluginStore(app_data_root() / "plugins")
    return approved_contribution(entry, store, enabled_plugin_ids(store))


def require_active_contribution(entry: RegisteredContribution, registry: PluginRegistry, store: PluginStore) -> None:
    item = entry.contribution
    try:
        active = registry.resolve(item.slot, item.id)
    except KeyError:
        active = None
    if active is not entry or not approved_contribution(entry, store, enabled_plugin_ids(store)):
        raise ValueError("This plugin contribution is no longer active.")


class _Source(Loader):
    def __init__(self, source: bytes, filename: str) -> None:
        self.source = source
        self.filename = filename

    def create_module(self, spec):
        return None

    def exec_module(self, module) -> None:
        module.__file__ = self.filename
        exec(compile(self.source, self.filename, "exec", dont_inherit=True), module.__dict__)


class _InstalledModuleFinder(MetaPathFinder):
    """Resolve only this plugin's relative imports, with no bytecode cache."""

    def __init__(self, name: str, installed: InstalledPlugin, assets: dict[str, bytes], manifest: PackageManifest) -> None:
        self.name = name
        self.assets = assets
        self.source_root = installed.path
        if (installed.path / "package.zip").is_file():
            # A trusted plugin may open bundled data relative to __file__.
            # Keep the verified files alive for late imports and pinned work.
            runtime = TemporaryDirectory(prefix="raman-plugin-", ignore_cleanup_errors=True)
            finalize(self, runtime.cleanup)
            self.source_root = Path(runtime.name)
            (self.source_root / "plugin.json").write_bytes(manifest.source_bytes)
            for relative, content in assets.items():
                target = self.source_root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)

    def find_spec(self, fullname, path=None, target=None):
        if fullname == self.name:
            module = "payload"
        elif fullname.startswith(self.name + "."):
            module = "payload/" + fullname[len(self.name) + 1:].replace(".", "/")
        else:
            return None
        for name, is_package in ((module + "/__init__.py", True), (module + ".py", False)):
            if name in self.assets:
                loader = _Source(self.assets[name], str(self.source_root / name))
                return spec_from_loader(fullname, loader, is_package=is_package)
        return None


def _presentation_access(plugin: Plugin, manifest: PackageManifest) -> dict[tuple[str, str], tuple[str, ...]]:
    access = {(item.slot, item.id): item.access for item in manifest.presentation_contributions}
    for item in plugin.contributions:
        if item.slot == PIPELINE_SLOT and manifest.activation == REFRESH_PRESENTATION:
            if not isinstance(item.implementation, PipelineDefinition) or item.implementation.id != item.id:
                raise ValueError(f"Invalid declarative workflow for UI package contribution {item.id!r}.")
            continue
        key = (item.slot, item.id)
        if key not in access:
            continue
        implementation = item.implementation
        if not isinstance(implementation, _PRESENTATION_TYPES[item.slot]):
            raise ValueError(f"Invalid implementation for UI contribution {item.id!r}.")
        descriptor = implementation
        if isinstance(implementation, ActionBinding):
            descriptor = implementation.descriptor
            if (not isinstance(descriptor, ActionDescriptor)
                    or not isinstance(descriptor.availability, ActionAvailability)
                    or not callable(getattr(implementation.handler, "invoke", None))):
                raise ValueError(f"Invalid action binding for UI contribution {item.id!r}.")
        elif isinstance(implementation, MenuDescriptor):
            target = implementation.target_id
            if not isinstance(target, str) or PLACEMENT_PERMISSIONS.get(target) not in access[key]:
                raise ValueError(f"UI menu {item.id!r} does not match its declared placement scope.")
        elif isinstance(implementation, PanelDescriptor):
            if implementation.target_id not in (None, "sidebar.processing", "sidebar.tab"):
                raise ValueError(f"Unsupported shortcut target for UI panel {item.id!r}.")
        if descriptor.id != item.id:
            raise ValueError(f"The descriptor ID for UI contribution {item.id!r} does not match.")
    return access


def analysis_parameters(item: Contribution) -> tuple[ParameterSpec, ...]:
    """Validate metadata for numeric controls drawn by the desktop host."""
    specs = item.options.get("parameters", ())
    if not isinstance(specs, tuple) or len(specs) > 16:
        raise ValueError(f"Invalid parameter declarations for analysis provider {item.id!r}.")
    names = set()
    labels = set()
    for spec in specs:
        if (type(spec) is not ParameterSpec or not isinstance(spec.id, str)
                or not _ANALYSIS_PARAMETER_ID.fullmatch(spec.id) or spec.id in names
                or not isinstance(spec.label, str) or not spec.label.strip()
                or len(spec.label) > 120 or not spec.label.isprintable()
                or spec.label.strip().casefold() in labels or type(spec.odd_only) is not bool):
            raise ValueError(f"Invalid parameter declarations for analysis provider {item.id!r}.")
        names.add(spec.id)
        labels.add(spec.label.strip().casefold())
    return specs


def _analysis_access(plugin: Plugin, manifest: PackageManifest) -> dict[tuple[str, str], tuple[str, ...]]:
    access = {(item.slot, item.id): item.access for item in manifest.analysis_contributions}
    for item in plugin.contributions:
        if (item.slot, item.id) not in access:
            continue
        if (not callable(item.implementation) or not isinstance(item.label, str) or not item.label.strip()
                or len(item.label) > 120 or not item.label.isprintable()):
            raise ValueError(f"Invalid registered analysis provider {item.id!r}.")
        analysis_parameters(item)
    return access


def _register(
    installed: InstalledPlugin, registry: PluginRegistry, permissions: PermissionStore, *,
    immediate_release: ReleaseIdentity | None = None,
    validate: Callable[[PluginRegistry], None] | None = None,
    only_slots: frozenset[str] | None = None,
) -> bool:
    def allowed(manifest):
        return (manifest.runtime == PYTHON_RUNTIME and bool(manifest.contributions)
                and all(slot in only_slots for slot, _ in manifest.contributions))

    if only_slots is not None and not allowed(read_installed_manifest(installed.path)):
        return False
    manifest, assets = read_installed_package(installed.path)
    if only_slots is not None and not allowed(manifest):
        return False  # Check the verified manifest as well, not just the preflight metadata.
    if (manifest.id, manifest.version) != (installed.id, installed.version):
        raise ValueError("Installed plugin ID or version does not match its selection.")
    if immediate_release is not None and manifest.identity != immediate_release:
        raise ValueError("The installed build changed. Review its permissions again.")
    if manifest.runtime != PYTHON_RUNTIME or (
        immediate_release is not None and manifest.activation not in LIVE_PYTHON_ACTIVATIONS
    ):
        return False  # Declarative packages and restart-only activation use other paths.
    if not permissions.allowed(manifest.identity, TRUSTED_PYTHON):
        raise _PermissionRequired("Trusted Python permission is required for this exact plugin build.")
    from vibrational_finder.runtime_compat import check_current_runtime
    check_current_runtime(json.loads(manifest.source_bytes))
    name = f"_raman_plugin_{installed.id.replace('-', '_')}_{next(_generation)}"
    finder = _InstalledModuleFinder(name, installed, assets, manifest)
    sys.meta_path.insert(0, finder)
    try:
        plugin = importlib.import_module(name).PLUGIN
        if not isinstance(plugin, Plugin) or (plugin.id, plugin.version, plugin.api_version) != (
            manifest.id, manifest.version, manifest.api_version,
        ):
            raise ValueError("Plugin registration does not match its manifest.")
        if {(item.slot, item.id) for item in plugin.contributions} != set(manifest.contributions):
            raise ValueError("Plugin contributions do not match its manifest.")
        requested_access = _presentation_access(plugin, manifest) | _analysis_access(plugin, manifest)
        if immediate_release is None:
            registry.register(plugin, release=manifest.identity, requested_access=requested_access)
        else:
            candidate = registry.with_live_release(
                plugin, release=manifest.identity, requested_access=requested_access,
                interchangeable_slots=_INTERCHANGEABLE_SLOTS.get(manifest.activation, frozenset()),
            )
            if validate is not None:
                validate(candidate)
            registry.adopt_live_release(candidate)
    except BaseException:
        sys.meta_path.remove(finder)
        for key in list(sys.modules):
            if key == name or key.startswith(name + "."):
                sys.modules.pop(key, None)
        raise
    return True


def activate_installed_plugin(
    store: PluginStore, registry: PluginRegistry, release: ReleaseIdentity, *,
    validate: Callable[[PluginRegistry], None] | None = None,
) -> bool:
    """Activate the exact approved build, retaining previous implementations for pinned work."""
    if registry.installed_version(release.plugin_id) == release.version:
        return False
    entry = next((item for item in store.installed() if item.id == release.plugin_id), None)
    if entry is None or not entry.enabled or entry.version != release.version:
        return False
    active = _register(entry, registry, PermissionStore(store.root), immediate_release=release, validate=validate)
    if active:
        _remember_activation(store, entry)
    return active


def _remember_activation(store: PluginStore, entry: InstalledPlugin) -> None:
    try:
        store.remember_activation(entry)
    except (OSError, ValueError):
        # A read-only profile can still run an already verified and permitted build.
        pass


def load_installed_plugins(
    store: PluginStore, registry: PluginRegistry, *, only_slot: str | None = None,
    only_slots: frozenset[str] | None = None,
    progress: LoadObserver | None = None, defer_ui: set[str] | None = None,
    only_ids: frozenset[str] | None = None,
) -> tuple[PluginLoadIssue, ...]:
    """Load approved releases, optionally restricted to a set of slots.

    A filtered session never changes the general session's remembered build.
    """
    if only_slot is not None:
        only_slots = frozenset({only_slot})
    try:
        entries = store.installed()
    except (OSError, ValueError) as exc:
        return (PluginLoadIssue("", str(exc)),)
    progress = progress or load_observer.get()
    pending = []
    for installed in entries:
        if not installed.enabled or (only_ids is not None and installed.id not in only_ids):
            continue
        try:
            manifest = read_installed_manifest(installed.path)
        except (OSError, ValueError, RecursionError):
            manifest = None  # Preserve the normal error and last-active recovery path.
        if manifest is not None:
            slots = {slot for slot, _ in manifest.contributions}
            if only_slots is not None and (not slots or not slots <= only_slots or manifest.runtime != PYTHON_RUNTIME):
                continue
            if (defer_ui is not None and manifest.runtime == PYTHON_RUNTIME and slots
                    and slots <= PRESENTATION_LIVE_SLOTS | ANALYSIS_LIVE_SLOTS):
                defer_ui.add(installed.id)
                continue
        pending.append((installed, manifest.name if manifest else installed.id))
    issues = []
    permissions = PermissionStore(store.root)
    for index, (installed, name) in enumerate(pending, 1):
        event = PluginLoadEvent(installed.id, installed.version, name, index, len(pending))
        if progress:
            progress(event)
        try:
            active = _register(installed, registry, permissions, only_slots=only_slots)
            if active and (only_slots is None or only_ids is not None):
                _remember_activation(store, installed)
        except _PermissionRequired as exc:
            issues.append(PluginLoadIssue(installed.id, str(exc), permission_denied=True))
        except (Exception, SystemExit) as exc:
            issues.append(PluginLoadIssue(installed.id, f"{type(exc).__name__}: {exc}"))
        else:
            if progress:
                progress(replace(event, status="ready" if active else "skipped"))
            continue
        version = installed.last_active
        recovered = False
        if version and version != installed.version:
            try:
                previous = replace(installed, version=version, path=store.release_path(installed.id, version))
                recovered = _register(previous, registry, permissions, only_slots=only_slots)
            except (Exception, SystemExit):
                # The staged build's error stays visible; never recover by bypassing an old permission.
                pass
        if progress:
            progress(replace(event, status="fallback" if recovered else "failed", error=issues[-1].message))
    return tuple(issues)


class PluginSession:
    """Keep one registry for long-lived dispatchers, publishing a completed batch on the UI thread."""

    def __init__(self, store: PluginStore, registry: PluginRegistry):
        self.store, self.registry = store, registry
        self.issues = ()
        self.pending = set()
        self._started = False
        self._lock = RLock()

    def start(self, *, defer_ui=False):
        with self._lock:
            if self._started:
                return
            self._started = True
            self.issues = load_installed_plugins(self.store, self.registry,
                                                 defer_ui=self.pending if defer_ui else None)
            if not self.pending:
                self._cleanup()

    def load_pending(self, progress: LoadObserver):
        candidate = copy(self.registry)
        issues = load_installed_plugins(self.store, candidate, only_ids=frozenset(self.pending),
                                        only_slots=PRESENTATION_LIVE_SLOTS | ANALYSIS_LIVE_SLOTS,
                                        progress=progress)
        return candidate, issues

    def publish(self, result):
        candidate, issues = result
        self.registry.adopt_live_release(candidate)
        self.issues += issues
        self.pending.clear()
        self._cleanup()

    def _cleanup(self):
        if not any(issue.plugin_id == "" for issue in self.issues):
            self.issues += tuple(PluginLoadIssue(ident, message) for ident, message in self.store.cleanup_inactive())
