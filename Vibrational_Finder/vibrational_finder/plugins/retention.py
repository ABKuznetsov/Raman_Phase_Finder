"""Rollback choices shared by both plugin centers. Never delete an input ZIP."""
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from vibrational_finder.component_store import atomic
from vibrational_finder.component_updates import text
from vibrational_finder.core.app_paths import raman_profile_root, sci_runtime_root, shared_updates
from . import github_catalog as github
from .online_catalog import OnlineCatalog


def _receipt(digest):
    if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Invalid archive digest.")
    return github._profile() / "receipts" / (digest + ".json")


def _download(digest):
    return raman_profile_root(sci_runtime_root()) / "updates" / digest / "plugin.zip"


def desktop_question(key):
    prior = github._directory(sci_runtime_root(), key) / "previous.json"
    if prior.exists():
        return text("Restore the previous plugin? A download may be required.",
                    "Вернуть предыдущую версию плагина? Может потребоваться скачивание.")
    return text("Restore the bundled plugin?", "Вернуть комплектный плагин?")


def remember_source(release, commit=""):
    atomic(_receipt(release.sha256), json.dumps([release.id, release.version, release.size,
                                                 release.source, commit]).encode())


def finish_download(release, path, ask):
    """Only invoked after the package was verified and installed."""
    if not release.source:
        remember_source(release)
    target = _download(release.sha256)
    message = text("Delete the downloaded ZIP? Choose No to keep a copy in ",
                   "Удалить скачанный ZIP? Если выбрать «Нет», копия сохранится в ")
    if not ask(message + str(target.parent)):
        data = path.read_bytes()
        if sha256(data).hexdigest() != release.sha256:
            raise ValueError("Plugin checksum mismatch.")
        atomic(target, data)


def question(ident, version, digest, shared):
    if shared and not shared_updates():
        return ""
    caption = text(f"Keep {ident} {version} for offline rollback?",
                   f"Оставить {ident} {version} для отката без интернета?")
    if _download(digest).is_file():
        detail = text("The saved ZIP is available for rollback.", "Для отката можно использовать сохранённый ZIP.")
    elif _receipt(digest).is_file():
        detail = text("If you choose No, rollback needs the original release online.",
                      "Если выбрать «Нет», для отката понадобится скачать эту версию, пока она доступна.")
    else:
        detail = text("No download link. If you choose No, keep your original ZIP for rollback.",
                      "Ссылки на скачивание нет. Если выбрать «Нет», для отката понадобится исходный ZIP.")
    if shared:
        detail += text("\nRemoving this version affects ALL users and needs administrator approval.",
                       "\nУдаление этой версии затронет ВСЕХ пользователей и потребует прав администратора.")
    return caption + "\n" + detail


def previous_build(store, entry, version, ask):
    if not entry or entry.version == version:
        return True
    if entry not in store.installed():
        raise ValueError(text("Plugin selection changed.", "Выбранный плагин изменился."))
    package = entry.path / "package.zip"
    if package.is_file():
        digest = sha256(package.read_bytes()).hexdigest()
    else:
        digest = (entry.path / ".archive-sha256").read_text(encoding="ascii")
    prompt = question(entry.id, entry.version, digest, package.is_file())
    return ask(prompt) if prompt else True


def fetch(ident, version, digest, target):
    """Resolve a saved copy or a pinned remote release. Never trust a moving branch."""
    from vibrational_finder.component_updates import _get
    receipt = _receipt(digest)
    if _download(digest).is_file():
        data = _download(digest).read_bytes()
    elif receipt.is_file():
        name, tag, size, source, commit = json.loads(receipt.read_bytes())
        if ((name, tag) != (ident, version) or type(size) is not int or not 0 < size <= github.MAX_ZIP):
            raise ValueError("Invalid rollback receipt.")
        if source:
            if source not in (github.PLUGIN_CATALOG, *github.sources()) or not re.fullmatch("[0-9a-f]{40}", commit):
                raise ValueError("Reconnect the original plugin repository.")
            key = github.DESKTOP.get(ident, ident)
            url = f"https://raw.githubusercontent.com/{github.repository(source)}/{commit}/desktop_plugins/{key}/plugin.zip"
            data = _get(url, size)
        else:
            catalog = OnlineCatalog.from_environment()
            release = catalog and next((r for r in catalog.check() if (r.id, r.version, r.sha256) ==
                                        (ident, version, digest)), None)
            if not release:
                raise ValueError(text("Original release unavailable.", "Исходная версия недоступна."))
            catalog.download(release, target)
            data = target.read_bytes()
        if len(data) != size:
            raise ValueError("Incomplete plugin download.")
    else:
        raise ValueError(text(f"Choose Update from file and open the original ZIP for {version}.",
                              f"Выберите «Обновить из файла» и откройте исходный ZIP версии {version}."))
    if sha256(data).hexdigest() != digest:
        raise ValueError("Plugin checksum mismatch.")
    target.write_bytes(data)


def restore_missing(store, entry, digest):
    from .package_store import inspect_package
    with TemporaryDirectory(prefix="restore-") as directory:
        path = Path(directory) / "plugin.zip"
        fetch(entry.id, entry.previous, digest, path)
        preview = inspect_package(path)
        if (preview.manifest.id, preview.manifest.version) != (entry.id, entry.previous):
            raise ValueError("Unexpected plugin version.")
        if entry not in store.installed():
            raise ValueError("The selected plugin has changed.")
        store.install(path, expected_sha256=digest)
