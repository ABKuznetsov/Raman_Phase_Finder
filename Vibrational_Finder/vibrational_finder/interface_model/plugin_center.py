"""Presentation and profile actions shared by the two plugin centers."""
from pathlib import Path

from vibrational_finder.core.app_paths import host_root
from vibrational_finder.apps.distribution import component
from vibrational_finder.apps.frontend_startup import current_frontend, read_frontend_preference
from vibrational_finder.apps.interface_settings import InterfaceSettings
from vibrational_finder.core.app_paths import sci_runtime_root
from vibrational_finder.metadata import HOST_VERSION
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


def available_version(latest, ident, current):
    if latest is None:
        return "—"
    item = latest.get(ident)
    if item is not None and (current == "—" or offers({ident: item}, {ident: current})):
        return item.version
    return tr("No updates")


def qt_enabled():
    return (read_frontend_preference() or current_frontend()) == "qt"


def qt_version():
    root = host_root()
    if (root / "toolkit/components.json").is_file():
        try:
            component(root, sci_runtime_root(), "qt", acquire=False)
        except (OSError, ValueError):
            return "—"
    from vibrational_finder.plugins.github_catalog import desktop_version
    return desktop_version(sci_runtime_root(), "qt")


def toggle_qt():
    options = InterfaceSettings()
    target = "tkinter" if options.frontend == "qt" else "qt"
    options.save(target, options.russian, options.scale)
    return options.note(target)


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
    from vibrational_finder.plugins.github_catalog import DESKTOP, desktop_version

    versions = {item.id: item.version for item in entries}
    versions.update({ident: desktop_version(sci_runtime_root(), key) for ident, key in DESKTOP.items()})
    return versions


def offers(latest, installed):
    from vibrational_finder.plugins.github_catalog import origin
    return [item for key, item in latest.items()
            if key not in installed or (
                stable_version(item.version) > stable_version(installed[key])
                and (not item.source or item.source == origin(key)))]


def catalog_label(item, installed):
    version = installed.get(item.id)
    from vibrational_finder.plugins.github_catalog import repository
    source = repository(item.source) if item.source else item.url.split("/")[2]
    return f"{source} · {item.name} ({item.id})   " + (f"{version} → " if version else "") + item.version


def plugin_updates():
    """Only notify for installed plugins. The full catalog is available on request."""
    from vibrational_finder.plugins.online_catalog import OnlineCatalog
    from vibrational_finder.plugins.package_store import PluginStore, BACKGROUND_WORKER_RUNTIME
    from vibrational_finder.core.app_paths import app_data_root

    catalog = OnlineCatalog.from_environment()
    if catalog is None:
        raise ValueError(tr("Downloads unavailable."))
    latest = latest_releases(catalog.check())
    root = app_data_root()
    usual = PluginStore(root / "plugins")
    workers = PluginStore(root / "plugin-workers" / "background-v1", runtime=BACKGROUND_WORKER_RUNTIME)
    installed = installed_versions((*usual.installed(), *workers.installed()))
    return tuple(catalog_label(item, installed) for item in offers(latest, installed) if item.id in installed)


def can_restore(key):
    from vibrational_finder.plugins.github_catalog import active
    return key is not None and active(sci_runtime_root(), key) is not None


def catalog_status(catalog):
    errors = getattr(catalog, "errors", ())
    return "\n".join(errors) or tr("No new plugins or updates in the verified catalog.")


SOURCE_HINT = "Additional GitHub repositories, one URL per line. Remove a line to disconnect. Only add sources you trust."
