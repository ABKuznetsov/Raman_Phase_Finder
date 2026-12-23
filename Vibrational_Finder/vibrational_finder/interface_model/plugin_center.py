"""Presentation and profile actions shared by the two plugin centers."""
from dataclasses import dataclass
import os
from time import monotonic

from vibrational_finder.core.app_paths import host_root, sci_runtime_root
from vibrational_finder.apps.distribution import component, offline
from vibrational_finder.apps.frontend_startup import current_frontend, read_frontend_preference
from vibrational_finder.apps.interface_settings import InterfaceSettings
from vibrational_finder.metadata import HOST_VERSION
from vibrational_finder.plugins import github_catalog as github
from vibrational_finder.plugins.online_catalog import OnlineRelease
from vibrational_finder.plugins.permissions import PLACEMENT_PERMISSIONS, SCIENCE_PERMISSIONS
from .language import tr

COLUMNS = ("Plugin", "Enabled", "Permissions", "Installed version", "Available version")


def stable_version(version: str) -> tuple[tuple[int, ...], bool]:
    core, separator, _suffix = version.partition("-")
    return tuple(map(int, core.split("."))), not separator


def latest_releases(releases):
    latest = {}
    for item in releases:
        key = stable_version(item.version)
        if key[1] and (item.id not in latest or key > stable_version(latest[item.id].version)):
            latest[item.id] = item
    return latest


@dataclass(frozen=True)
class CatalogVersions:
    latest: dict[str, OnlineRelease]
    bundled: dict[str, str]
    errors: tuple[str, ...] = ()


_DISPLAY_CACHE_SECONDS = 300
_recent_check = None


def automatic_checks():
    return os.getenv("IR_RAMAN_CHECK_UPDATES", "1") == "1"


def check_catalog(catalog, *, automatic=False):
    """Run in a worker. Only display checks may reuse a recent successful result."""
    global _recent_check
    if offline():
        raise ValueError(tr("Downloads unavailable."))
    key = None
    if isinstance(catalog, github.GitHubCatalog):
        key = (sci_runtime_root(), HOST_VERSION, tuple(github.sources()))
        recent = _recent_check
        if automatic and recent and recent[0] == key and monotonic() < recent[1]:
            return recent[2]
        _recent_check = None
    latest = latest_releases(catalog.check())
    result = CatalogVersions(latest, dict(getattr(catalog, "bundled_versions", {})),
                             tuple(getattr(catalog, "errors", ())))
    if key and not result.errors:
        _recent_check = key, monotonic() + _DISPLAY_CACHE_SECONDS, result
    return result


def display_versions(catalog, *, automatic=False):
    """Keep a failed request distinct from a successfully checked, empty feed."""
    try:
        return check_catalog(catalog, automatic=automatic)
    except (OSError, ValueError, RecursionError) as exc:
        return CatalogVersions({}, {}, (str(exc) or tr("Unavailable"),))


def available_version(versions, ident, current):
    if versions is None:
        return "—"
    # Earlier Qt builds pass the mapping returned by latest_releases directly.
    if isinstance(versions, dict):
        versions = CatalogVersions(versions, {})
    item = versions.latest.get(ident)
    if item is not None and (not item.source or item.source == github.origin(ident)):
        return item.version
    if ident in versions.bundled:
        return versions.bundled[ident]
    if ident in github.DESKTOP or versions.errors or github.recorded_origin(ident) is not None:
        return tr("Unavailable")
    return tr("Offline plugin")


def qt_enabled():
    return (read_frontend_preference() or current_frontend()) == "qt"


def qt_version():
    root = host_root()
    if (root / "toolkit/components.json").is_file():
        try:
            component(root, sci_runtime_root(), "qt", acquire=False)
        except (OSError, ValueError):
            return "—"
    return github.desktop_version(sci_runtime_root(), "qt")


def toggle_qt():
    options = InterfaceSettings()
    target = "tkinter" if options.frontend == "qt" else "qt"
    return options.save(target, options.russian, options.scale)


def requests(info):
    for item in info.numerical_methods:
        if item.placements is not None:
            yield item.id, SCIENCE_PERMISSIONS[item.slot]
            for place in item.placements:
                yield item.id, PLACEMENT_PERMISSIONS[place]
    for item in (*info.presentation_contributions, *info.analysis_contributions):
        for scope in item.access:
            yield item.id, scope


def permissions_text(info, policy):
    if info is None:
        return "—"
    grants = policy.allowed_contributions(info.identity)
    scopes = set(requests(info))
    granted = sum(policy.allowed(info.identity, scope) for scope in info.permissions)
    return tr("{n} of {total}").format(n=granted + len(scopes & grants), total=len(info.permissions) + len(scopes))


def installed_versions(entries):
    versions = {item.id: item.version for item in entries}
    versions.update({ident: github.desktop_version(sci_runtime_root(), key) for ident, key in github.DESKTOP.items()})
    return versions


def offers(latest, installed):
    return [item for key, item in latest.items()
            if key not in installed or (
                stable_version(item.version) > stable_version(installed[key])
                and (not item.source or item.source == github.origin(key)))]


def catalog_label(item, installed):
    version = installed.get(item.id)
    source = github.repository(item.source) if item.source else item.url.split("/")[2]
    return f"{source} · {item.name} ({item.id})   " + (f"{version} → " if version else "") + item.version


def plugin_updates():
    """Only notify for installed plugins. The full catalog is available on request."""
    from vibrational_finder.plugins.online_catalog import OnlineCatalog
    from vibrational_finder.plugins.package_store import PluginStore, BACKGROUND_WORKER_RUNTIME
    from vibrational_finder.core.app_paths import app_data_root

    catalog = OnlineCatalog.from_environment()
    if catalog is None:
        raise ValueError(tr("Downloads unavailable."))
    latest = check_catalog(catalog).latest
    root = app_data_root()
    usual = PluginStore(root / "plugins")
    workers = PluginStore(root / "plugin-workers" / "background-v1", runtime=BACKGROUND_WORKER_RUNTIME)
    installed = installed_versions((*usual.installed(), *workers.installed()))
    return tuple(catalog_label(item, installed) for item in offers(latest, installed) if item.id in installed)


def can_restore(key):
    return key is not None and github.active(sci_runtime_root(), key) is not None


def catalog_status(catalog):
    errors = getattr(catalog, "errors", ())
    return "\n".join(errors) or tr("No new plugins or updates in the verified catalog.")


SOURCE_HINT = "Additional GitHub repositories, one URL per line. Remove a line to disconnect. Only add sources you trust."
