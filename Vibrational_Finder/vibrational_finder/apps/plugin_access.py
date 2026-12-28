"""Review installed plugin builds without importing their executable code."""

from contextlib import nullcontext
from dataclasses import dataclass
from zipfile import BadZipFile

from vibrational_finder.core.app_paths import app_data_root
from vibrational_finder.interface_model.language import tr
from vibrational_finder.interface_model.plugin_permissions import permission_labels
from vibrational_finder.plugins.package_store import (
    BACKGROUND_WORKER_RUNTIME, NUMERICAL_WORKER_RUNTIMES, PUBLICATION_RELEASE,
    PUBLICATION_LEGACY, PUBLICATION_ORIGINAL, PUBLICATION_PREVIOUS,
    InstalledPlugin, PackageManifest, PluginStore, read_installed_manifest, read_installed_package,
)
from vibrational_finder.plugins.permissions import PermissionStore, ReleaseIdentity, TRUSTED_PYTHON


def plugin_stores(root):
    return (PluginStore(root / "plugins"),
            PluginStore(root / "plugin-workers" / "background-v1", runtime=BACKGROUND_WORKER_RUNTIME))


def _labels(info):
    scope, = info.permissions
    title = "Allow Python code for this build" if scope == TRUSTED_PYTHON else "Allow ranking Match candidates"
    return {scope: tr(title), **permission_labels(info)}


_PYTHON_WARNING = ("Only trust code you have reviewed. Python plugins can access your files and network. "
                   "These controls are not a sandbox.")
_DFT_PREDECESSORS = (PUBLICATION_PREVIOUS, PUBLICATION_ORIGINAL, *PUBLICATION_LEGACY)


def _dft_keys(previous, labels):
    if previous in PUBLICATION_LEGACY:
        return {TRUSTED_PYTHON, *(key for key in labels if isinstance(key, tuple)
                                  and key[0] in ("raman-publication.open", "raman-publication.menu"))}
    return set(labels)


@dataclass(frozen=True)
class PermissionUpdate:
    entry: InstalledPlugin
    info: PackageManifest
    source: str
    previous: ReleaseIdentity | None
    inherited: frozenset
    requested: tuple
    reviewed: bool

    @property
    def labels(self):
        labels = _labels(self.info)
        return {key: labels[key] for key in self.requested}

    @property
    def notice(self):
        if self.reviewed:
            message = tr("This build will use its saved permissions.")
        elif self.previous is None:
            message = tr("Previous permissions could not be verified. Review all permissions for this build.")
        else:
            message = tr("Permissions to keep: {kept}. New requests: {new}. Existing denials will be kept.").format(
                kept=len(self.inherited), new=len(self.requested))
        if TRUSTED_PYTHON in self.inherited:
            message += "\n" + tr("Confirming allows the updated Python code to run with access to your files and network.")
        elif TRUSTED_PYTHON in self.requested:
            message += "\n" + tr(_PYTHON_WARNING)
        return message


def review_update(store, entry, info, source=""):
    """Compare exact (contribution ID, scope) pairs, including previously denied requests."""
    if entry is None:
        return None
    if entry.id != info.id or entry not in store.installed():
        raise ValueError(tr("The selected plugin has changed."))
    if entry.version == info.version:
        return None
    if source:
        from vibrational_finder.plugins.github_catalog import recorded_origin
        if recorded_origin(info.id) not in (None, source):
            raise ValueError(tr("The plugin repository has changed."))
    policy = PermissionStore(store.root)
    saved = policy.decisions(info.identity)
    labels = _labels(info)
    if saved is not None:  # Returning to a previously reviewed, identical package.
        return PermissionUpdate(entry, info, source, None, saved.intersection(labels), (), True)
    previous = None
    known = set()
    if (entry.path / "package.zip").is_file() or (entry.path / "plugin.json").is_file():
        prior = read_installed_package(entry.path)[0]
        if (prior.id, prior.version) != (entry.id, entry.version):
            raise ValueError(tr("The selected plugin has changed."))
        if (prior.runtime, prior.author) == (info.runtime, info.author):
            previous = prior.identity
            known.update(_labels(prior))
    elif info.identity == PUBLICATION_RELEASE:
        previous = next((p for p in _DFT_PREDECESSORS if p.version == entry.version), None)
        if previous:
            known = _dft_keys(previous, labels)
    allowed = policy.decisions(previous) if previous else None
    if allowed is None:
        previous = None
        known.clear()
    inherited = (allowed or frozenset()).intersection(known, labels)
    return PermissionUpdate(entry, info, source, previous, inherited, tuple(k for k in labels if k not in known), False)


def install_reviewed(stores, path, preview, *, expected_id=None, keep_previous=True, update=None, approved=None):
    info = preview.manifest
    store = stores[1] if info.runtime in NUMERICAL_WORKER_RUNTIMES else stores[0]
    for other in stores:
        if other is not store and any(item.id == info.id for item in other.installed()):
            raise ValueError(tr("This ID belongs to another plugin runtime."))
    if expected_id is not None:
        current = next((item for item in store.installed() if item.id == expected_id), None)
        if current is None or info.id != expected_id or current.version == info.version:
            raise ValueError(tr("Choose another version of the selected plugin."))

    def confirm(manifest):
        # Recheck after the UI and any system elevation prompt. No plug-in code runs here.
        if update != review_update(store, update.entry, manifest, update.source):
            raise ValueError(tr("Permissions changed. Reopen settings."))
        if update.reviewed:
            return nullcontext()
        scope, = manifest.permissions
        return PermissionStore(store.root).first_decision(manifest.identity, scope, update.inherited.union(selected))

    selected = frozenset(approved or ())
    if (update is not None and (update.info != info or (update.requested and approved is None)
                                or not selected.issubset(update.requested))) or (update is None and selected):
        raise ValueError(tr("Permissions changed. Reopen settings."))
    return store.install(path, expected_sha256=preview.sha256, keep_previous=keep_previous,
                         before_select=confirm if update is not None else None)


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
        labels = _labels(info)
        grants = policy.decisions(info.identity) or ()
        values = {key: key in grants for key in labels}
        notice = tr(_PYTHON_WARNING) if TRUSTED_PYTHON in labels else ""
        return cls(store, entry, info, values.copy(), values, labels, notice)

    def suggest_recovery(self):
        """Only prefill an explicit Permissions dialog for a missed legacy DFT update."""
        if self.info.identity != PUBLICATION_RELEASE:
            return ""
        policy = PermissionStore(self.store.root)
        if policy.decisions(self.info.identity) is not None:
            return ""
        for previous in _DFT_PREDECESSORS:
            if self.entry.previous and previous.version != self.entry.previous:
                continue
            saved = policy.decisions(previous)
            if saved is not None:
                keys = saved.intersection(_dft_keys(previous, self.labels))
                if keys:
                    self.values.update(dict.fromkeys(keys, True))
                    return tr("Permissions from DFT {version} are preselected. Check the new requests and save to apply.").format(
                        version=previous.version)
                break
        return ""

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
