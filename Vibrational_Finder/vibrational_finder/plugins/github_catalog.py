"""GitHub repository feeds. Catalog checks never download or run plugin code."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from http.client import HTTPException
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

from vibrational_finder.core.app_paths import (system_path, host_root, raman_profile_root, sci_runtime_root, shared_updates,
                                               shared_archive, shared_plugins_root)
from vibrational_finder.metadata import HOST_VERSION, PLUGIN_CATALOG
from .online_catalog import OnlineRelease, _release, _unique_pairs
from .package_store import inspect_package

DESKTOP = {"raman.qt": "qt", "raman.ru": "ru"}
MAX_ZIP = 32 * 1024 * 1024


def desktop_version(sci, key):
    pin = active(sci, key)
    return pin[0] if pin else bundled_version(key)


def bundled_version(key):
    from vibrational_finder import _plugin_root
    root = host_root()
    try:
        if (root / "toolkit/components.json").is_file():
            with ZipFile(root.parent / "plugins" / f"Raman-{key}-{HOST_VERSION}.zip") as package:
                return json.loads(package.read("update.json"))["version"]
        return json.loads((_plugin_root / key / "update.json").read_text(encoding="utf-8"))["version"]
    except (OSError, KeyError, ValueError, BadZipFile):
        return HOST_VERSION


def _directory(sci, key):
    return raman_profile_root(sci) / "components" / "desktop" / HOST_VERSION / key


def active(sci, key):
    from vibrational_finder.apps.distribution import Asset
    folder = _directory(sci, key)
    try:
        version, digest, size = json.loads((folder / "active.json").read_text(encoding="utf-8"))
        if not re.fullmatch(r"[0-9a-f]{64}", digest) or not re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6}){2}", version):
            return None
        path = _archive(sci, key, digest)
        from vibrational_finder.component_store import version_key
        if version_key(version) <= version_key(bundled_version(key)):
            return None
        if type(size) is int and 0 < size <= MAX_ZIP and Asset("plugin.zip", digest, size).valid(path):
            return version, path
    except (ValueError, TypeError, OSError):
        pass
    return None


def _archive(sci, key, digest):
    if key not in DESKTOP.values() or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Invalid desktop package.")
    legacy = _directory(sci, key) / digest / "plugin.zip"
    if shared_updates() and not legacy.is_file():
        return shared_plugins_root() / "desktop" / key / digest / "package.zip"
    return legacy


def restore(key):
    from .retention import fetch
    from vibrational_finder.component_store import atomic
    sci = sci_runtime_root()
    folder = _directory(sci, key)
    previous = folder / "previous.json"
    current = folder / "active.json"
    if not previous.exists():
        current.unlink(missing_ok=True)
        return
    version, digest, size = json.loads(previous.read_bytes())
    target = _archive(sci, key, digest)
    with TemporaryDirectory() as tmp:
        source = target
        if not source.exists():
            source = Path(tmp) / "plugin.zip"
            fetch("raman." + key, version, digest, source)
        _publish(source, target, key, version, digest, size)
    atomic(current, json.dumps([version, digest, size]).encode())
    previous.unlink()


def _publish(source, target, key, version, digest, size):
    from vibrational_finder.component_store import atomic
    from vibrational_finder.apps.distribution import Asset
    asset = Asset("plugin.zip", digest, size)
    if not asset.valid(source):
        raise ValueError("Plugin checksum mismatch.")
    validate_desktop(source, key, version, HOST_VERSION)
    if target.name == "package.zip":
        if not target.is_file():
            shared_archive("desktop", key, digest, digest, source=source)
    elif source != target:
        atomic(target, source.read_bytes())
    if not asset.valid(target):
        raise ValueError("Invalid installed plugin.")


def validate_desktop(path, key, version, host):
    from vibrational_finder.apps.distribution import valid_qt_member
    with ZipFile(path) as archive:
        names = set(archive.namelist())
        if len(names) != len(archive.infolist()) or len(names) > 1024 or sum(
                m.file_size for m in archive.infolist()) > 64 << 20:
            raise ValueError("Invalid desktop plugin archive.")
        slot = "ui.frontend" if key == "qt" else "ui.language"
        if json.loads(archive.read("plugin.json")) != {
            "id": "raman." + key, "host": host, "slot": slot, "api": 1,
        }:
            raise ValueError("Incompatible desktop plugin.")
        info = json.loads(archive.read("update.json"))
        if (info["id"], info["version"], info["catalog"]) != ("raman." + key, version, PLUGIN_CATALOG):
            raise ValueError("Invalid desktop update metadata.")
        names -= {"plugin.json", "update.json"}
        if key == "ru":
            data = json.loads(archive.read("messages.json"))
            if names != {"messages.json"} or not isinstance(data, dict) or not data or not all(
                    isinstance(v, str) for v in data.values()):
                raise ValueError("Invalid language package.")
        else:
            if not {"apps/finder_gui_next.py", "ui/__init__.py", "ui/analysis_windows.py"} <= names:
                raise ValueError("Incomplete Qt plugin.")
            for name in names:
                if not valid_qt_member(name):
                    raise ValueError("Unexpected Qt file.")
                if name.endswith(".py"):
                    compile(archive.read(name), name, "exec")
        if archive.testzip():
            raise ValueError("Damaged plugin archive.")


def activate(release, path, *, ask=None):
    from vibrational_finder.component_store import atomic, version_key
    if release.source != PLUGIN_CATALOG:
        raise ValueError("Reserved desktop plugin ID.")
    key = DESKTOP[release.id]
    sci = sci_runtime_root()
    if not (host_root() / "toolkit/components.json").is_file():
        raise ValueError("Desktop updates require an installed copy of Raman.")
    if version_key(release.version) <= version_key(desktop_version(sci, key)):
        raise ValueError("This plugin is already up to date.")
    data = path.read_bytes()
    if len(data) != release.size or sha256(data).hexdigest() != release.sha256:
        raise ValueError("Plugin checksum mismatch.")
    folder = _directory(sci, key)
    current = active(sci, key)
    keep = True
    if current:
        from .retention import question
        old = json.loads((folder / "active.json").read_bytes())
        prompt = question(release.id, current[0], old[1], current[1].name == "package.zip")
        if ask and prompt:
            keep = ask(prompt)
            if keep is None:
                return False
    package = _archive(sci, key, release.sha256)
    _publish(path, package, key, release.version, release.sha256, release.size)
    if current:
        atomic(folder / "previous.json", json.dumps(old).encode())
    else:
        (folder / "previous.json").unlink(missing_ok=True)
    atomic(folder / "active.json", json.dumps([release.version, release.sha256, release.size]).encode())
    if current and not keep and current[1] != package:
        if current[1].name == "package.zip":
            shared_archive("desktop", key, old[1], old[1])
        elif current[1].resolve() == system_path(current[1].absolute()):
            current[1].unlink(missing_ok=True)
    return True


def catalog_url(value):
    value = value.strip().rstrip("/")
    match = re.fullmatch(
        r"https://(?:github\.com/([\w-]+/[\w.-]+)(?:/tree/main(?:/desktop_plugins)?)?"
        r"|raw\.githubusercontent\.com/([\w-]+/[\w.-]+)/main/desktop_plugins/catalog\.json)",
        value, re.ASCII)
    if not match:
        raise ValueError("https://github.com/owner/repository")
    repo = match[1] or match[2]
    if repo.split("/")[1] in (".", ".."):
        raise ValueError("Invalid repository.")
    return f"https://raw.githubusercontent.com/{repo}/main/desktop_plugins/catalog.json"


def _profile():
    return raman_profile_root(sci_runtime_root()) / "components"


def sources():
    path = _profile() / "repositories.json"
    if not path.exists():
        return []
    return [catalog_url(url) for url in json.loads(path.read_text(encoding="utf-8"))][:8]


def save_sources(lines):
    from vibrational_finder.component_store import atomic
    urls = {}
    for line in lines.splitlines():
        if line.strip():
            url = catalog_url(line)
            if url.lower() != PLUGIN_CATALOG.lower():
                urls[url.lower()] = url
    if len(urls) > 8:
        raise ValueError("Maximum 8 repositories.")
    atomic(_profile() / "repositories.json", json.dumps(list(urls.values())).encode())


def repository(url):
    return "/".join(url.split("/")[3:5])


def source_text():
    return "\n".join("https://github.com/" + repository(url) for url in sources())


def recorded_origin(ident):
    path = _profile() / "origins" / (ident + ".json")
    return path.read_text(encoding="utf-8") if path.is_file() else None


def origin(ident):
    source = recorded_origin(ident)
    return PLUGIN_CATALOG if source is None else source


def remember(release):
    from vibrational_finder.component_store import atomic
    if release.source:
        url = release.source
        if url in [PLUGIN_CATALOG, *sources()]:
            atomic(_profile() / "origins" / (release.id + ".json"), url.encode())


def parse_catalog(data, source=PLUGIN_CATALOG, *, bundled=None):
    doc = json.loads(data, object_pairs_hook=_unique_pairs)
    if not isinstance(doc, dict) or doc.get("schema") != 1 or doc.get("catalog") != source:
        raise ValueError("Invalid Raman plugin catalog.")
    rows = doc.get("releases")
    if not isinstance(rows, list) or len(rows) > 256:
        raise ValueError("Invalid plugin list.")
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or row.get("catalog") != source or not isinstance(row.get("id"), str):
            raise ValueError("Invalid plugin metadata.")
        ident = row["id"]
        key = DESKTOP.get(ident, ident)
        if not isinstance(key, str) or not re.fullmatch("[a-z0-9][a-z0-9-]{0,62}", key) or ident in seen:
            raise ValueError("Invalid or duplicate plugin ID.")
        seen.add(ident)
        if ident in DESKTOP:
            if source != PLUGIN_CATALOG:
                raise ValueError("Reserved desktop plugin ID.")
            if not re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6}){2}", row["version"]):
                raise ValueError("Invalid desktop plugin version.")
            if row["host"] != HOST_VERSION:
                continue
            if row.get("bundled") is True:
                # Display metadata only. Bundled rows have no downloadable ZIP.
                if bundled is not None:
                    bundled[ident] = row["version"]
                continue
        url = source.rsplit("/", 1)[0] + "/" + key + "/plugin.zip"
        if row["url"] != url or row["size"] > MAX_ZIP:
            raise ValueError("Invalid plugin source or size.")
        item = _release(dict(id=key, name=row["name"], version=row["version"], url=url,
                             sha256=row["sha256"], size=row["size"]))
        yield OnlineRelease(ident, item.name, item.version, item.url, item.sha256, item.size, source)


class GitHubCatalog:
    def __init__(self):
        self.releases = ()
        self.bundled_versions = {}
        self.errors = []

    def check(self):
        from vibrational_finder.component_updates import _get
        self.releases = ()
        self.bundled_versions = {}
        self.errors = []
        items = {}
        success = False
        with ThreadPoolExecutor(max_workers=9, thread_name_prefix="Raman feed") as pool:
            requests = {url: pool.submit(_get, url, 512 * 1024) for url in [PLUGIN_CATALOG, *sources()]}
        for source, request in requests.items():
            bundled = {}
            try:
                releases = tuple(parse_catalog(request.result(), source, bundled=bundled))
            except (OSError, HTTPException, ValueError, TypeError, KeyError, RecursionError) as exc:
                self.errors.append(f"{repository(source)} · {exc}")
                continue
            success = True
            self.bundled_versions.update(bundled)
            for release in releases:
                owner = recorded_origin(release.id)
                if owner is not None and owner != source:
                    continue
                items.setdefault(release.id, release)
        if not success:
            raise ValueError("\n".join(self.errors))
        self.releases = tuple(items.values())
        return self.releases

    def download(self, release, path):
        from vibrational_finder.component_updates import _get
        if release not in self.releases:
            raise ValueError("Recheck the plugin catalog.")
        url = release.url
        commit = ""
        try:
            ref = _get(f"https://api.github.com/repos/{repository(release.source)}/git/ref/heads/main", 65536)
            candidate = json.loads(ref)["object"]["sha"]
            if re.fullmatch("[0-9a-f]{40}", candidate):
                commit = candidate
                url = url.replace("/main/desktop_plugins/", f"/{commit}/desktop_plugins/")
        except (OSError, HTTPException, ValueError, TypeError, KeyError):
            pass  # A rate limit must not block a verified install from main.
        data = _get(url, release.size)
        if len(data) != release.size or sha256(data).hexdigest() != release.sha256:
            raise ValueError("Plugin checksum mismatch. Recheck the catalog.")
        path = Path(path)
        with TemporaryDirectory(dir=path.parent) as tmp:
            package = Path(tmp) / "plugin.zip"
            package.write_bytes(data)
            if release.id in DESKTOP:
                validate_desktop(package, DESKTOP[release.id], release.version, HOST_VERSION)
            else:
                manifest = inspect_package(package).manifest
                if (manifest.id, manifest.version) != (release.id, release.version):
                    raise ValueError("Plugin ID or version mismatch.")
            package.replace(path)
        if commit:
            from .retention import remember_source
            remember_source(release, commit)
        return path
