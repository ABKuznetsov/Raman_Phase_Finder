"""Resolve the enabled, permitted data-only provider for a primary Match."""

from __future__ import annotations

from dataclasses import replace

from vibrational_finder.core.app_paths import app_data_root
from vibrational_finder.plugins.local_match_model import MODEL_PATH, LocalMatchModel, MatchFeatures, parse_model
from vibrational_finder.plugins.package_store import (
    LINEAR_MATCH_RUNTIME, InstalledPlugin, PackageManifest, PluginStore, read_installed_manifest,
    read_installed_package,
)
from vibrational_finder.plugins.permissions import MATCH_RANK, PermissionStore, ReleaseIdentity


class LocalMatchRankers:
    def __init__(self, store: PluginStore) -> None:
        self.store = store
        self.permissions = PermissionStore(store.root)

    def _releases(self, entry: InstalledPlugin) -> tuple[InstalledPlugin, ...]:
        # Never discover versions by walking release folders.
        versions = dict.fromkeys((entry.previous, *entry.history))
        return (entry, *(replace(entry, version=version, previous=None, path=self.store.release_path(entry.id, version))
                         for version in versions if version and version != entry.version))

    def _open(self, entry: InstalledPlugin) -> tuple[PackageManifest, dict[str, bytes]]:
        manifest, contents = read_installed_package(entry.path)
        if (
            (manifest.id, manifest.version) != (entry.id, entry.version)
            or manifest.runtime != LINEAR_MATCH_RUNTIME
            or MATCH_RANK not in manifest.permissions
        ):
            raise PermissionError("This installed plugin cannot rank Match.")
        if not self.permissions.allowed(manifest.identity, MATCH_RANK):
            raise PermissionError(f'Match permission is required for "{manifest.name}".')
        return manifest, contents

    def available(self) -> tuple[PackageManifest, ...]:
        supported = []
        for entry in self.store.installed():
            if not entry.enabled:
                continue
            for release in self._releases(entry):
                try:
                    if read_installed_manifest(release.path).runtime != LINEAR_MATCH_RUNTIME:
                        continue
                    manifest, contents = self._open(release)
                    parse_model(contents[MODEL_PATH])
                except (OSError, ValueError, RecursionError):
                    continue
                supported.append(manifest)
        return tuple(supported)

    def resolve(self, identity: ReleaseIdentity) -> LocalMatchModel:
        entry = next((item for item in self.store.installed() if item.id == identity.plugin_id), None)
        if entry is not None and entry.enabled:
            for release in self._releases(entry):
                if release.version != identity.version:
                    continue
                manifest, contents = self._open(release)
                if manifest.identity != identity:
                    raise PermissionError("The selected Match plugin build has changed. Select it again.")
                return parse_model(contents[MODEL_PATH])
        raise PermissionError("The selected Match plugin version is missing or disabled.")


def local_match_rankers() -> LocalMatchRankers:
    return LocalMatchRankers(PluginStore(app_data_root() / "plugins"))
