"""Rebuild the public plugin index without importing any plugin code."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

from stage_raman_release import desktop_plugins

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Vibrational_Finder"))
from vibrational_finder.metadata import APP_VERSION, PLUGIN_CATALOG
from vibrational_finder.component_store import version_key
from vibrational_finder.plugins.github_catalog import catalog_url, parse_catalog, validate_desktop, MAX_ZIP
from vibrational_finder.plugins.package_store import inspect_package


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def build(root, desktop=None, version=None):
    base = root / "desktop_plugins"
    rows = []
    for key, name in (("ru", "Русский язык"), ("qt", "Raman · Qt")):
        folder = base / key
        path = folder / "update.json"
        current = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        number = current.get("version", "1.0.0")
        if key == desktop:
            if not version or version_key(version) <= version_key(number):
                raise ValueError("Increase the plugin version.")
            number = version
        info = dict(id="raman." + key, version=number, name=name, host=APP_VERSION, catalog=PLUGIN_CATALOG)
        write(path, info)
        if key != desktop and (current.get("host") != APP_VERSION or not (folder / "plugin.zip").exists()):
            rows.append(dict(info, bundled=True))
    with TemporaryDirectory() as work:
        tmp = Path(work)
        desktop_plugins(root, tmp / "app", tmp / "plugins")
        for key in ("qt", "ru"):
            folder = base / key
            info = json.loads((folder / "update.json").read_text(encoding="utf-8"))
            package = tmp / "plugins" / f"Raman-{key}-{APP_VERSION}.zip"
            validate_desktop(package, key, info["version"], APP_VERSION)
            if not any(row["id"] == info["id"] for row in rows):
                target = folder / "plugin.zip"
                if key != desktop and target.exists() and package.read_bytes() != target.read_bytes():
                    raise ValueError(f"Changed {key} files require a new plugin version.")
                shutil.copyfile(package, target)
                rows.append(release(info, target))
    return publish(base, rows, PLUGIN_CATALOG)


def publish(base, rows, source):
    if not base.is_dir():
        raise ValueError(f"Missing directory: {base}")
    for package in sorted(base.glob("*/plugin.zip")):
        if package.parent.name in ("ru", "qt"):
            continue
        if package.is_symlink() or package.parent.is_symlink() or package.stat().st_size > MAX_ZIP:
            raise ValueError(f"Invalid plugin path or size: {package}")
        manifest = inspect_package(package).manifest
        if manifest.id != package.parent.name:
            raise ValueError(f"Rename {package.parent} to {manifest.id}")
        info = dict(id=manifest.id, name=manifest.name, version=manifest.version, catalog=source)
        write(package.parent / "update.json", info)
        rows.append(release(info, package))
    index = dict(schema=1, catalog=source, releases=rows)
    list(parse_catalog(json.dumps(index), source))
    write(base / "catalog.json", index)
    return rows


def release(info, package):
    data = package.read_bytes()
    url = info["catalog"].rsplit("/", 1)[0] + "/" + package.parent.name + "/plugin.zip"
    return dict(info, url=url, size=len(data), sha256=sha256(data).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--desktop", choices=["ru", "qt"])
    parser.add_argument("--version")
    parser.add_argument("--repository", help="Additional GitHub repository URL")
    parser.add_argument("--root", type=Path, help="Local checkout of the additional repository")
    args = parser.parse_args()
    if bool(args.desktop) != bool(args.version):
        parser.error("Use --desktop and --version together.")
    if bool(args.repository) != bool(args.root) or (args.repository and args.desktop):
        parser.error("Use --repository and --root together without --desktop.")
    if args.repository:
        releases = publish(args.root / "desktop_plugins", [], catalog_url(args.repository))
    else:
        releases = build(ROOT, args.desktop, args.version)
    for row in releases:
        print(row["id"], row["version"])
