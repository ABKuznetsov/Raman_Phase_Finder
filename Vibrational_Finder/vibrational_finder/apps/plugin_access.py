"""Review installed plugin builds without importing their executable code."""

from dataclasses import dataclass
from zipfile import BadZipFile

from vibrational_finder.core.app_paths import app_data_root
from vibrational_finder.interface_model.language import tr
from vibrational_finder.interface_model.plugin_permissions import permission_labels
from vibrational_finder.plugins.package_store import (
    BACKGROUND_WORKER_RUNTIME, NUMERICAL_WORKER_RUNTIMES, PluginStore, read_installed_manifest, read_installed_package,
)
from vibrational_finder.plugins.permissions import PermissionStore, TRUSTED_PYTHON


def plugin_stores(root):
    return (PluginStore(root / "plugins"),
            PluginStore(root / "plugin-workers" / "background-v1", runtime=BACKGROUND_WORKER_RUNTIME))


def install_reviewed(stores, path, preview, *, expected_id=None, keep_previous=True):
    info = preview.manifest
    store = stores[1] if info.runtime in NUMERICAL_WORKER_RUNTIMES else stores[0]
    for other in stores:
        if other is not store and any(item.id == info.id for item in other.installed()):
            raise ValueError(tr("This ID belongs to another plugin runtime."))
    if expected_id is not None:
        current = next((item for item in store.installed() if item.id == expected_id), None)
        if current is None or info.id != expected_id or current.version == info.version:
            raise ValueError(tr("Choose another version of the selected plugin."))
    return store.install(path, expected_sha256=preview.sha256, keep_previous=keep_previous)


@dataclass
class Access:
    store: object
    entry: object
    info: object
    initial: dict
    values: dict
    labels: dict
    notice: str

    @classmethod
    def load(cls, store, entry, *, verify_package=False):
        if verify_package and entry not in store.installed():
            raise ValueError(tr("The selected plugin has changed."))
        info = read_installed_package(entry.path)[0] if verify_package else read_installed_manifest(entry.path)
        if (info.id, info.version) != (entry.id, entry.version):
            raise ValueError(tr("The selected plugin has changed."))
        policy = PermissionStore(store.root)
        scope, = info.permissions
        labels = {scope: tr("Allow Python code for this build" if scope == TRUSTED_PYTHON
                            else "Allow ranking Match candidates")}
        values = {scope: policy.allowed(info.identity, scope)}
        grants = policy.allowed_contributions(info.identity)
        for key, label in permission_labels(info).items():
            labels[key] = label
            values[key] = key in grants
        notice = (tr("Only trust code you have reviewed. Python plugins can access your files and network. These controls are not a sandbox.")
                  if scope == TRUSTED_PYTHON else "")
        return cls(store, entry, info, values.copy(), values, labels, notice)

    def verify(self):
        if self.entry not in self.store.installed() or read_installed_package(self.entry.path)[0].identity != self.info.identity:
            raise ValueError(tr("The selected plugin has changed."))
        if self.initial != Access.load(self.store, self.entry).initial:
            raise ValueError(tr("Permissions changed. Reopen settings."))

    def apply(self):
        self.verify()
        policy = PermissionStore(self.store.root)
        identity = self.info.identity
        scope, = self.info.permissions
        if not self.values[scope]:
            policy.set_allowed(identity, scope, False)
        policy.set_allowed_contributions(identity, {k: self.values[k] for k in self.initial if k != scope})
        if self.values[scope]:
            policy.set_allowed(identity, scope, True)
        self.initial = self.values.copy()


def plugin_access():
    root = app_data_root()
    result = {}
    for store in plugin_stores(root):
        for entry in store.installed():
            try:
                access = Access.load(store, entry)
                result[f"{entry.id} · {entry.version}"] = access
            except (OSError, ValueError, TypeError, RuntimeError, BadZipFile, RecursionError) as exc:
                result[entry.id] = str(exc)
    result["Raman · Qt"] = tr("Bundled component. No additional permissions required.")
    result[tr("Russian language")] = tr("Bundled component. No additional permissions required.")
    return result


def permission_report():
    rows = []
    for label, item in plugin_access().items():
        if isinstance(item, str):
            rows.append(dict(label=label, message=item))
            continue
        scope, = item.info.permissions
        rows.append(dict(label=label, id=item.entry.id, version=item.entry.version,
                         enabled=item.entry.enabled, scope=scope, allowed=item.initial[scope],
                         contributions=[dict(id=k[0], scope=k[1], allowed=allowed)
                                        for k, allowed in item.initial.items() if isinstance(k, tuple)]))
    return rows
