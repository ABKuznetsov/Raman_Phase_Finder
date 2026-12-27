"""Common update feed and non-blocking controller for Tk and Qt."""
from __future__ import annotations

from dataclasses import dataclass
from email.parser import BytesParser
from hashlib import sha256
from http.client import IncompleteRead
from io import BytesIO
import json
import os
import platform
from queue import Empty, SimpleQueue
import re
import sys
from threading import Thread
from time import monotonic, sleep, time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from zipfile import ZipFile

from . import component_store as store
from .apps.distribution import Asset, offline
from .core.app_paths import host_root, raman_profile_root, sci_runtime_root
from .interface_model.language import tr
from .metadata import GITHUB_REPOSITORY, GITHUB_URL, HOST_VERSION, MIN_SHELL_HOST, MIN_MAC_HOST, MIN_CORE, UPDATE_MANIFEST_URL
from .metadata import PACKAGED_CORE, PACKAGED_DIGEST, PACKAGED_SIZE
from .runtime_compat import satisfies

SHELL_INDEX = f"https://raw.githubusercontent.com/{GITHUB_REPOSITORY}/main/toolkit/updates/layers.json"
CORE_INDEX = "https://pypi.org/pypi/scientific-core/json"
PARTS = (*store.PARTS, "plugins")
DELAY_MS = 5000
POLL_MS = 120
TIMEOUT = 45
# The offline wheel and fallback download share the same verified release.
_MIRROR = store.Pin("core", PACKAGED_CORE, PACKAGED_DIGEST)
_MIRROR_URL = (f"https://github.com/ABKuznetsov/Scientific-Core/releases/download/"
               f"v{PACKAGED_CORE}/{_MIRROR.name}")
_NETWORK = (OSError, IncompleteRead)


def text(english, russian):
    return russian if tr("File") == "Файл" else english


def title(part):
    if part == "plugins":
        return text("Plugins", "Плагины")
    return text("Raman shell", "Оболочка Raman") if part == "shell" else "Scientific Core"


def _error(exc):
    if "UNEXPECTED_EOF" in str(exc):
        return text("The secure connection was interrupted. Please retry.",
                    "Защищённое соединение прервалось. Повторите попытку.")
    return str(exc)[:240] or type(exc).__name__


def _get(url, limit):
    for attempt in range(3):
        try:
            return _download(url, limit)
        except _NETWORK as exc:
            if attempt == 2 or (isinstance(exc, HTTPError) and exc.code < 500):
                raise
            sleep(0.3 * (attempt + 1))


def _download(url, limit):
    if offline():
        raise ValueError(text("Offline mode", "Нет доступа к сети"))
    with urlopen(Request(url, headers={"User-Agent": f"Raman/{HOST_VERSION}"}), timeout=10) as response:
        final = urlsplit(response.geturl())
        if final.scheme != "https" or final.netloc not in {
            urlsplit(url).netloc, "release-assets.githubusercontent.com", "objects.githubusercontent.com"
        }:
            raise ValueError("Unexpected update origin")
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("Update exceeds size limit")
        return data


@dataclass(frozen=True)
class Release:
    pin: store.Pin
    url: str
    size: int
    notes: str

    def __post_init__(self):
        if type(self.size) is not int or not 0 < self.size <= store.LIMIT[self.pin.part]:
            raise ValueError("Invalid release size")
        if self.pin.part == "shell":
            valid = self.url == f"{GITHUB_URL}/releases/download/v{self.pin.version}/{self.pin.name}"
        else:
            valid = re.fullmatch(r"https://files\.pythonhosted\.org/packages/(?:[A-Za-z0-9_-]+/)+"
                                 + re.escape(self.pin.name), self.url)
        if not valid and not (self.pin == _MIRROR and self.url == _MIRROR_URL):
            raise ValueError("Invalid release URL")

    def verified_payload(self):
        try:
            payload = _get(self.url, self.size)
        except _NETWORK:
            if self.pin != _MIRROR or self.url == _MIRROR_URL:
                raise
            payload = _get(_MIRROR_URL, self.size)
        if len(payload) != self.size:
            raise ValueError("Incomplete download")
        if sha256(payload).hexdigest() != self.pin.digest:
            raise ValueError("SHA-256 mismatch")
        with ZipFile(BytesIO(payload)) as archive:
            members = archive.infolist()
            if (len(members) > 2500 or sum(m.file_size for m in members) > 64 << 20 or
                    len({m.filename for m in members}) != len(members)):
                raise ValueError("Invalid wheel contents")
            project = self.pin.name.split("-")[0]
            info = f"{project}-{self.pin.version}.dist-info/"
            meta = BytesParser().parsebytes(archive.read(info + "METADATA"))
            if (meta["Name"].lower().replace("-", "_") != project or meta["Version"] != self.pin.version
                    or meta.get_all("Requires-Dist") or not compatible(meta.get("Requires-Python"))):
                raise ValueError("Incompatible wheel metadata")
            if self.pin.part == "core" and any(not m.filename.startswith(("scientific_core/", info)) for m in members):
                raise ValueError("Invalid Scientific Core package")
        return payload

    def install(self, *, keep_previous=True):
        if not hasattr(store, "launch_pin"):
            # The 1.0.4 updater has no retention keyword arguments.
            store.change(self.pin.part, "install", self.pin, self.verified_payload())
            return
        store.change(self.pin.part, "install", self.pin, self.verified_payload(),
                     source=[self.url, self.size], keep_previous=keep_previous)


def rollback(part):
    record = store.state(strict=True)
    previous = store.pin(record, part, "previous")
    if previous and not previous.path.is_file():
        source = record[part].get("previous_source")
        if not source:
            raise ValueError(text("No download link for this version.", "Нет ссылки на эту версию."))
        release = Release(previous, *source, "")
        store.change(part, "rollback", previous, release.verified_payload())
    else:
        store.change(part, "rollback")


def retention_question(part):
    data = store.state()
    current = store.pin(data, part)
    if not current or (part == "core" and not data[part].get("source")):
        return ""
    warning = text(" Removing a shared archive affects all accounts and requires administrator approval.",
                   " Удаление общего пакета затрагивает все учётные записи и потребует прав администратора."
                   ) if current.path.name == "package.whl" else ""
    return text(f"Keep {current.version} for offline rollback? If you choose No, rollback will require a download "
                "and the original release must still be available.",
                f"Оставить {current.version} на диске для отката без интернета? Если выбрать «Нет», "
                "при откате понадобится скачать эту версию, пока она доступна.") + warning


def compatible(requirements):
    try:
        return not requirements or satisfies(sys.version.split()[0], requirements)
    except ValueError:
        return False


@dataclass(frozen=True)
class Installer:
    asset: Asset
    version: str

    @property
    def notes(self):
        return text("Full update. Save your project. Confirm installation in the system installer.",
                    "Полное обновление. Сохраните проект и подтвердите установку в системном установщике.") + "\n" + self.asset.name

    def install(self):
        from .native_updates import _url, launch
        pool = raman_profile_root(sci_runtime_root()) / "updates"
        for attempt in range(3):
            try:
                path = self.asset.obtain(pool, _url(self.version, self.asset))
                break
            except _NETWORK:
                if attempt == 2:
                    raise
                sleep(0.5)
        launch(path)


def _installer_offer():
    from .native_updates import installer, NoInstaller
    data = json.loads(_get(UPDATE_MANIFEST_URL, 2 << 20))
    if data.get("app_id") != "ir_raman_phase_finder" or data.get("channel") != "stable":
        raise ValueError("Invalid Raman installer catalogue")
    if store.version_key(data["version"]) <= store.version_key(HOST_VERSION):
        return None
    try:
        asset, version = installer(data, sys.platform, platform.machine())
    except NoInstaller:
        return None
    if store.version_key(version) > store.version_key(HOST_VERSION):
        return Installer(asset, version)


def lookup(part):
    if part == "plugins":
        from .interface_model.plugin_center import plugin_updates
        return plugin_updates()
    current = store.version_key(store.selected(part))
    if part == "shell":
        # Compare the native launcher, never the version of a staged updater.
        host = store.version_key(HOST_VERSION)
        minimum = MIN_MAC_HOST if sys.platform == "darwin" else MIN_SHELL_HOST
        if host < store.version_key(minimum):
            return _installer_offer()
        catalog = json.loads(_get(SHELL_INDEX, 2 << 20))
        if catalog["app_id"] != "ir_raman_phase_finder" or catalog["manifest_version"] != 1:
            raise ValueError("Invalid Raman catalogue")
        entry = catalog["shell"]
        if entry.get("installer_bridge"):
            return None
        required = entry.get("minimum_host", minimum)
        if sys.platform == "darwin":
            required = entry.get("minimum_host_macos", required)
        if host < store.version_key(required):
            if store.version_key(entry["version"]) <= current:
                return None
            return _installer_offer()
        if entry["host_api"] != 1 or entry["sdk_api"] != 1:
            raise ValueError(text("New installer required", "Нужен новый установщик"))
        pin = store.Pin("shell", entry["version"], entry["sha256"])
        if entry["name"] != pin.name:
            raise ValueError("Wrong shell package")
        offer = Release(pin, entry["url"], entry["size_bytes"], str(entry["summary"])[:32768])
        return offer if store.version_key(pin.version) > current else None

    try:
        catalog = json.loads(_get(CORE_INDEX, 4 << 20))
    except _NETWORK:
        if current >= store.version_key(_MIRROR.version):
            raise
        return Release(_MIRROR, _MIRROR_URL, PACKAGED_SIZE,
                       text("PyPI unavailable. Verified Core from Scientific Core on GitHub.",
                            "PyPI недоступен. Проверенная копия ядра из репозитория Scientific Core на GitHub."))
    if catalog["info"]["name"].lower().replace("_", "-") != "scientific-core":
        raise ValueError("Unexpected PyPI project")
    best = None
    for version, files in catalog["releases"].items():
        if not store.VERSION.fullmatch(version):
            continue
        key = store.version_key(version)
        if key <= current or (key[3] < 3 and current[3] >= 3):
            continue
        for file in files:
            if (file.get("yanked") or file.get("filename") != f"scientific_core-{version}-py3-none-any.whl"
                    or not compatible(file.get("requires_python"))):
                continue
            pin = store.Pin("core", version, file["digests"]["sha256"])
            if best is None or key > store.version_key(best.pin.version):
                best = Release(pin, file["url"], file["size"], "")
    if best and best.pin.version == catalog["info"].get("version"):
        description = catalog["info"].get("description") or ""
        return Release(best.pin, best.url, best.size, description[:4096])
    return best


def update_decision(part, action, offer, confirm, ask_keep):
    """Return retention choice, or None when the user cancels."""
    if part not in ("shell", "core") or action not in ("install", "rollback", "reset"):
        raise ValueError("Invalid component action.")
    if action != "install":
        return True if confirm(confirmation(action)) else None
    if isinstance(offer, Release) and offer.pin.part == part:
        question = retention_question(part)
        return ask_keep(question) if question else True
    if part == "shell" and isinstance(offer, Installer):
        return True
    raise ValueError("Check for updates again.")


def apply_update(part, action, offer, keep_previous):
    if part not in ("shell", "core") or type(keep_previous) is not bool:
        raise ValueError("Invalid component choice.")
    if action == "rollback":
        rollback(part)
    elif action == "reset":
        store.change(part, action)
    elif action == "install" and isinstance(offer, Release) and offer.pin.part == part:
        offer.install(keep_previous=keep_previous)
    elif action == "install" and part == "shell" and isinstance(offer, Installer):
        offer.install()
    else:
        raise ValueError("Check for updates again.")


def update_cli(*, install, keep_previous=None, part="shell"):
    """Use the same checks, retention policy and installer as both desktops."""
    if part not in ("shell", "core"):
        raise ValueError("Unknown component.")
    current = store.selected(part)
    offer = lookup(part)
    label = "Raman" if part == "shell" else title(part)
    if offer is None:
        print(f"{label} {current} is up to date.")
        return 0
    native = isinstance(offer, Installer)
    name = offer.asset.name if native else offer.pin.name
    print(f"{label} {HOST_VERSION if native else current} -> {name}")
    if install:
        if not (host_root() / "toolkit/components.json").is_file():
            raise ValueError("Run the update from an installed copy of Raman.")

        def ask_keep(question):
            if keep_previous is not None:
                return keep_previous
            if sys.stdin and sys.stdin.isatty():
                print(question + " [Y/n]", file=sys.stderr, flush=True)
                return input().strip().casefold() not in ("no", "n", "н", "нет")
            return True

        keep = update_decision(part, "install", offer, None, ask_keep)
        if keep is not None:
            apply_update(part, "install", offer, keep)
            print("Confirm installation in your system." if native else f"Restart Raman to use the updated {part}.")
    return 0


def _settings():
    return raman_profile_root(sci_runtime_root()) / "components" / "update-checks.json"


def preferences():
    try:
        data = json.loads(_settings().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(**values):
    store.atomic(_settings(), json.dumps({**preferences(), **values}).encode())


def _stamp(part):
    return f"{HOST_VERSION}/{part}/{store.RUNNING.get(part, HOST_VERSION)}"


def due():
    settings = preferences()
    if not settings.get("startup", True) or offline():
        return set()
    result = set()
    for part in PARTS:
        last = settings.get(_stamp(part))
        if not isinstance(last, (int, float)) or not 0 <= time() - last < 86400:
            result.add(part)
    return result


class Controller:
    """Only poll on the UI thread. Workers never call widgets or change loaded modules."""

    def __init__(self, after, present):
        self.after = after
        self.present = present
        self.offers = {}
        self.errors = {}
        self.requested = set()
        self.pending = set()
        self.busy = False
        self.manual = False
        self.status = os.environ.get("RAMAN_VERSION_WARNING", "")
        self.installed = (host_root() / "toolkit/components.json").is_file()
        self.generation = 0

    def schedule(self):
        if self.installed and os.getenv("IR_RAMAN_CHECK_UPDATES", "1") == "1":
            self.after(DELAY_MS, self._automatic)

    def _automatic(self):
        if self.generation == 0:
            parts = due()
            if parts:
                self._start(parts, False)

    def check(self, manual=True):
        if self.busy:
            self.present()
            return
        if not manual:
            self._automatic()
            return
        if self.pending:
            self.manual = True
            for part in set(PARTS) - self.requested:
                self._request(part)
        else:
            self._start(set(PARTS), True)
        self.present()

    def _request(self, part):
        self.requested.add(part)
        self.pending.add(part)
        results = self.results
        def fetch():
            try:
                results.put((part, lookup(part), ""))
            except Exception as exc:
                results.put((part, None, _error(exc)))
        Thread(target=fetch, daemon=True).start()

    def _start(self, parts, manual):
        self.generation += 1
        self.manual = manual
        self.status = os.environ.get("RAMAN_VERSION_WARNING", "")
        self.results = SimpleQueue()
        self.offers.clear()
        self.errors.clear()
        self.requested = set()
        self.deadline = monotonic() + TIMEOUT
        for part in parts:
            self._request(part)
        self._later(self._poll)

    def _later(self, callback):
        generation = self.generation
        self.after(POLL_MS, lambda: callback() if self.generation == generation else None)

    def _poll(self):
        while True:
            try:
                part, offer, error = self.results.get_nowait()
            except Empty:
                break
            self.pending.discard(part)
            if error:
                self.errors[part] = error
            else:
                if offer:
                    self.offers[part] = offer
                if self.installed:
                    try:
                        save(**{_stamp(part): int(time())})
                    except OSError:
                        pass
        if self.pending and monotonic() < self.deadline:
            self._later(self._poll)
            return
        for part in self.pending:
            self.errors[part] = text("Timed out", "Время ожидания истекло")
        self.pending.clear()
        # Keep the order stable regardless of which background check finished first.
        self.offers = {k: self.offers[k] for k in PARTS if k in self.offers}
        if self.manual or (self.offers and preferences().get("startup", True)):
            self.present()

    def cancel(self):
        if not self.busy:
            self.generation += 1
            self.pending.clear()

    def activate(self, part, action, confirm, ask_keep):
        if self.busy or self.pending or not self.installed:
            return
        offer = self.offers.get(part)
        keep = update_decision(part, action, offer, confirm, ask_keep)
        if keep is not None and offer is self.offers.get(part):
            self.change(part, action, keep_previous=keep)

    def change(self, part, action, *, keep_previous=True):
        if self.busy or self.pending or not self.installed:
            return
        offer = self.offers.get(part)
        self.busy = True
        self.status = (text("Downloading and verifying…", "Загрузка и проверка…") if action == "install"
                       else text("Verifying compatibility…", "Проверка совместимости…"))
        self.present()
        result = SimpleQueue()
        def work():
            try:
                apply_update(part, action, offer, keep_previous)
                result.put("")
            except Exception as exc:
                result.put(_error(exc))
        def finish():
            try:
                error = result.get_nowait()
            except Empty:
                self._later(finish)
                return
            self.busy = False
            if not error:
                self.offers.pop(part, None)
            if error:
                self.status = title(part) + " — " + error
            elif action == "install" and isinstance(offer, Installer):
                self.status = text("Confirm installation in the system installer.", "Подтвердите установку в системном установщике.")
            else:
                self.status = text("Saved. Restart Raman to apply.", "Готово. Перезапустите Raman для применения.")
            self.present()
        Thread(target=work, daemon=True).start()
        self._later(finish)

    def view(self, part):
        if part == "plugins":
            info = text("Installed plugins", "Установленные плагины")
            if part in self.pending:
                message = text("Checking for updates…", "Проверяем обновления…")
            elif part in self.errors:
                message = text("Could not check. ", "Не удалось проверить. ") + self.errors[part]
            elif self.offers.get(part):
                message = "\n".join(self.offers[part])
            elif part in self.requested:
                message = text("No plugin updates.", "Обновлений плагинов нет.")
            else:
                message = text("Already checked today.", "Сегодня уже проверено.")
            message += "\n\n" + text("Open the plugin catalog to choose new plugins or updates.",
                                      "Откройте каталог, чтобы выбрать новые плагины или обновления.")
            return info, message, not (self.pending or self.busy), None, False
        data = store.state()
        current = store.pin(data, part)
        active = current.version if current else store.BASE[part]
        old = store.pin(data, part, "previous")
        prev = (old.version if old else store.BASE[part]) if "previous" in data.get(part, {}) else None
        release = self.offers.get(part)
        waiting = part == "shell" and getattr(sys.modules[__package__], "_needs_core", False)
        details = ("Raman" if part == "shell" else title(part)) + f"  {HOST_VERSION if waiting else store.RUNNING[part]}"
        if active != store.RUNNING[part]:
            details += "\n" + text("After restart", "После перезапуска") + f"  {active}"
        if part in self.pending:
            message = text("Checking for updates…", "Проверяем обновления…")
        elif part in self.errors:
            message = text("Could not check. ", "Не удалось проверить. ") + self.errors[part]
        elif release:
            message = release.notes or text("Release notes unavailable.", "Список изменений не опубликован.")
        elif part in self.requested:
            message = text("Up to date.", "Новых версий нет.")
        else:
            message = text("Already checked today.", "Сегодня уже проверено.")
        if waiting and not self.pending and not release and part not in self.errors:
            message = text(f"Install Scientific Core {MIN_CORE} or later and restart to activate Raman {active}.",
                           f"Установите Scientific Core {MIN_CORE} или новее и перезапустите программу для запуска Raman {active}.")
        if isinstance(release, Installer):
            details += text("\nLauncher upgrade required", "\nТребуется обновить загрузчик")
        elif release:
            details += f"\n{active}  →  {release.pin.version}"
        enabled = self.installed and not self.pending and not self.busy
        return details, message, enabled and bool(release), prev if enabled else None, enabled and active != store.BASE[part]


def hint(controller):
    if not controller.installed:
        return text("Installation requires an installed copy of Raman.", "Для установки нужна установленная копия Raman.")
    return text("Changes take effect on restart. Save your project before closing.",
                "Изменения вступят в силу после перезапуска. Сохраните проект перед выходом.")


def confirmation(action):
    if action == "rollback":
        return text("Use the previous version after restart?", "Вернуться к предыдущей версии после перезапуска?")
    return text("Use the bundled version after restart?", "Вернуть встроенную версию после перезапуска?")
