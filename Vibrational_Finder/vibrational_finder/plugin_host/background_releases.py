"""Select approved, verified numerical release bytes without importing plugin code."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
import json
from pathlib import Path
from typing import TYPE_CHECKING

from vibrational_finder.cancellation import JobCancelled
from vibrational_finder.core.app_paths import app_data_root
from vibrational_finder.plugin_api.analysis import MATCH_SLOT
from vibrational_finder.plugin_api.background import BASELINE_SLOT, MethodRef, ParameterSpec, normalize_parameters
from vibrational_finder.plugin_api.custom_analysis import CUSTOM_SLOT, CustomInputPort, CustomOutputPort
from vibrational_finder.plugin_api.match_recipe import MatchRecipe
from vibrational_finder.plugins.package_store import (
    BACKGROUND_ENTRYPOINT, BACKGROUND_WORKER_RUNTIME, NUMERICAL_WORKER_RUNTIMES, InstalledPlugin, PackageManifest, PluginStore,
    read_installed_manifest, read_installed_package,
)
from vibrational_finder.plugins.permissions import (
    PLACEMENT_PERMISSIONS, SCIENCE_PERMISSIONS, TRUSTED_PYTHON, PermissionStore, ReleaseIdentity,
)

if TYPE_CHECKING:
    from vibrational_finder.plugin_host.background_runner import BackgroundRunner


@dataclass(frozen=True, slots=True)
class BackgroundMethodSpec:
    method: MethodRef
    label: str
    parameters: tuple[ParameterSpec, ...]
    slot: str = BASELINE_SLOT
    entrypoint: str | None = None
    recipe: MatchRecipe | None = None
    input_kind: str | None = None
    output_kind: str | None = None
    input_ports: tuple[CustomInputPort, ...] = ()
    output_ports: tuple[CustomOutputPort, ...] = ()
    placements: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class PluginTool:
    placement: str
    label: str
    method: MethodRef

    @property
    def id(self) -> str:
        ref = self.method
        return ":".join((ref.plugin_id, ref.version, ref.digest, ref.contribution_id, self.placement))


@dataclass(frozen=True, slots=True)
class VerifiedBackgroundRelease:
    spec: BackgroundMethodSpec
    source: bytes


def _specs(manifest: PackageManifest, identity: ReleaseIdentity) -> tuple[BackgroundMethodSpec, ...]:
    if (manifest.runtime not in NUMERICAL_WORKER_RUNTIMES or manifest.identity != identity
            or not manifest.numerical_methods or manifest.sdk_version != 1):
        raise ValueError("The installed background build does not match the reviewed release.")
    return tuple(
        BackgroundMethodSpec(
            MethodRef(identity.plugin_id, declared.id, identity.version, identity.digest,
                      contract_version=manifest.sdk_version),
            declared.label,
            declared.parameters,
            slot=declared.slot,
            entrypoint=declared.entrypoint,
            recipe=declared.recipe,
            input_kind=declared.input_kind,
            output_kind=declared.output_kind,
            input_ports=declared.input_ports,
            output_ports=declared.output_ports,
            placements=declared.placements,
        )
        for declared in manifest.numerical_methods
    )


class BackgroundReleases:
    """Keep the last successfully probed release until a replacement is activated."""

    def __init__(self, store: PluginStore | None = None, runner: BackgroundRunner | None = None) -> None:
        if store is None:
            store = PluginStore(app_data_root() / "plugin-workers" / "background-v1", runtime=BACKGROUND_WORKER_RUNTIME)
        if store.runtime not in NUMERICAL_WORKER_RUNTIMES:
            raise ValueError("Background releases require their own worker plugin store.")
        if runner is None:
            from vibrational_finder.plugin_host.background_runner import BackgroundRunner

            runner = BackgroundRunner()
        self.store = store
        self.runner = runner
        self._permissions = PermissionStore(store.root)

    @staticmethod
    def _active_identity(entry: InstalledPlugin) -> ReleaseIdentity | None:
        if not entry.enabled or entry.last_active is None or entry.last_active_digest is None:
            return None
        return ReleaseIdentity(entry.id, entry.last_active, entry.last_active_digest)

    def _entry(self, plugin_id: str) -> InstalledPlugin:
        entry = next((entry for entry in self.store.installed() if entry.id == plugin_id and entry.enabled), None)
        if entry is None:
            raise ValueError("This background plugin is no longer installed and enabled.")
        return entry

    def _require_permission(self, identity: ReleaseIdentity) -> None:
        if not self._permissions.allowed(identity, TRUSTED_PYTHON):
            raise ValueError("Trusted Python permission is required for this exact background release.")

    def _verify(self, path: Path, identity: ReleaseIdentity) -> tuple[tuple[BackgroundMethodSpec, ...], bytes]:
        self._require_permission(identity)
        try:
            manifest, assets = read_installed_package(path)
        except (OSError, ValueError, RecursionError) as exc:
            raise ValueError("The background release files could not be verified.") from exc
        from vibrational_finder.runtime_compat import check_current_runtime
        check_current_runtime(json.loads(manifest.source_bytes))
        return _specs(manifest, identity), assets[BACKGROUND_ENTRYPOINT]

    def activated_methods(self) -> tuple[BackgroundMethodSpec, ...]:
        """Read activated build metadata, before checking individual use grants."""
        try:
            entries = self.store.installed()
        except (OSError, ValueError, RecursionError):
            return ()
        methods = []
        for entry in entries:
            identity = self._active_identity(entry)
            if identity is None or not self._permissions.allowed(identity, TRUSTED_PYTHON):
                continue
            try:
                manifest = read_installed_manifest(self.store.release_path(entry.id, identity.version))
                methods.extend(_specs(manifest, identity))
            except (OSError, ValueError, RecursionError):
                continue
        return tuple(methods)

    @staticmethod
    def _identity_for(method: MethodRef) -> ReleaseIdentity:
        return ReleaseIdentity(method.plugin_id, method.version, method.digest)

    def _allowed_methods(self) -> Iterator[tuple[BackgroundMethodSpec, frozenset[tuple[str, str]]]]:
        grants_by_identity: dict[ReleaseIdentity, frozenset[tuple[str, str]]] = {}
        for spec in self.activated_methods():
            if spec.placements is None:
                yield spec, frozenset()
                continue
            identity = self._identity_for(spec.method)
            if identity not in grants_by_identity:
                grants_by_identity[identity] = self._permissions.allowed_contributions(identity)
            grants = grants_by_identity[identity]
            if (spec.method.contribution_id, SCIENCE_PERMISSIONS[spec.slot]) in grants:
                yield spec, grants

    def available(self) -> tuple[BackgroundMethodSpec, ...]:
        """Discover usable methods without loading code or starting a child."""
        return tuple(spec for spec, _ in self._allowed_methods())

    def placed_tools(self) -> tuple[PluginTool, ...]:
        return tuple(
            PluginTool(placement, spec.label, spec.method)
            for spec, grants in self._allowed_methods()
            for placement in spec.placements or ()
            if (spec.method.contribution_id, PLACEMENT_PERMISSIONS[placement]) in grants
        )

    def require_tool(self, tool: PluginTool) -> BackgroundMethodSpec:
        spec = self.resolve(tool.method).spec
        if tool.placement not in (spec.placements or ()) or not self._permissions.allowed_for(
            self._identity_for(tool.method), tool.method.contribution_id, PLACEMENT_PERMISSIONS[tool.placement],
        ):
            raise ValueError("This plugin tool no longer has permission for this placement.")
        return spec

    def activate(
        self, identity: ReleaseIdentity, *, cancelled: Callable[[], bool] | None = None,
    ) -> BackgroundMethodSpec:
        """Return the first method for callers of the legacy singleton API."""
        return self.activate_package(identity, cancelled=cancelled)[0]

    def activate_package(
        self, identity: ReleaseIdentity, *, cancelled: Callable[[], bool] | None = None,
    ) -> tuple[BackgroundMethodSpec, ...]:
        """Activate all methods in the reviewed release, or keep the previous release."""
        if cancelled is not None and cancelled():
            raise JobCancelled()
        entry = self._entry(identity.plugin_id)
        if entry.version != identity.version:
            raise ValueError("This background release is no longer the selected version.")
        specs, source = self._verify(entry.path, identity)
        first = specs[0]
        if first.slot == MATCH_SLOT:
            self.runner.probe_match(
                source, entrypoint=first.entrypoint, parameters=normalize_parameters(first.parameters, {}),
                cancelled=cancelled,
            )
        elif first.slot == CUSTOM_SLOT:
            if first.entrypoint is None:
                raise ValueError("Custom analysis requires a named entrypoint.")
            self.runner.probe_custom(source, entrypoint=first.entrypoint, cancelled=cancelled)
        elif first.entrypoint is not None:
            methods = []
            for spec in specs:
                if spec.entrypoint is None:
                    raise ValueError("Each bundle method needs a named entrypoint.")
                methods.append((spec.slot, spec.entrypoint, normalize_parameters(spec.parameters, {})))
            self.runner.probe_bundle(source, methods=tuple(methods), cancelled=cancelled)
        elif first.slot == BASELINE_SLOT:
            self.runner.probe(source, cancelled=cancelled)
        else:
            self.runner.probe(source, slot=first.slot, cancelled=cancelled)
        # Commit revalidates the desired version, source, permission and cancellation under the store lock.
        self.store.remember_activation(entry, identity=identity, cancelled=cancelled)
        return specs

    def resolve(self, method: MethodRef) -> VerifiedBackgroundRelease:
        if type(method.contract_version) is not int:
            raise ValueError("Numerical method contract versions must be integers.")
        entry = self._entry(method.plugin_id)
        identity = self._active_identity(entry)
        if identity is None or (method.version, method.digest) != (identity.version, identity.digest):
            raise ValueError("This exact background release is no longer active.")
        specs, source = self._verify(self.store.release_path(entry.id, identity.version), identity)
        spec = next((spec for spec in specs if spec.method == method), None)
        if spec is None or self._active_identity(self._entry(entry.id)) != identity:
            raise ValueError("This exact background release is no longer active.")
        self._require_permission(identity)
        if spec.placements is not None and not self._permissions.allowed_for(
            identity, method.contribution_id, SCIENCE_PERMISSIONS[spec.slot],
        ):
            raise ValueError("Calculation permission is required for this method.")
        return VerifiedBackgroundRelease(spec, source)
