"""Cross-platform release checks and handoff to the native installer."""
import json
from pathlib import Path
import platform
import re
import subprocess
import sys

from vibrational_finder.apps.distribution import Asset, remote
from vibrational_finder.core.app_paths import raman_profile_root
from vibrational_finder.metadata import APP_VERSION, GITHUB_URL, UPDATE_MANIFEST_URL

_TARGETS = {"darwin": ("macos", (".pkg",)), "win32": ("windows", (".exe", ".msi")),
            "linux": ("linux", (".deb", ".rpm"))}


def _version(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,8}\.[0-9]{1,8}\.[0-9]{1,8}", value):
        raise ValueError("Invalid stable version")
    return tuple(map(int, value.split(".")))


def _arch(value):
    value = str(value).lower()
    return {"amd64": "x86_64", "aarch64": "arm64", "x64": "x86_64"}.get(value, value)


def _url(version, asset):
    return f"{GITHUB_URL}/releases/download/v{version}/{asset.name}"


def installer(data, system, cpu) -> tuple[Asset, str]:
    default_version = data.get("version")
    _version(default_version)
    if system not in _TARGETS or _arch(cpu) not in {"x86_64", "arm64"}:
        raise ValueError("Unsupported operating system or architecture")
    target, extensions = _TARGETS[system]
    if system == "linux":
        if Path("/etc/debian_version").exists():
            extensions = (".deb",)
        elif Path("/etc/redhat-release").exists() or Path("/etc/SuSE-release").exists():
            extensions = (".rpm",)
    assets = data.get("assets")
    if not isinstance(assets, list):
        raise ValueError("Missing installer list")
    for arch in (_arch(cpu), "universal"):
        for record in assets:
            if not isinstance(record, dict) or record.get("platform") != target or record.get("type") != "installer":
                continue
            if _arch(record.get("arch", record.get("architecture"))) != arch:
                continue
            if not str(record.get("name")).lower().endswith(extensions):
                continue
            version = record.get("version", default_version)
            _version(version)
            item = Asset(record["name"], record.get("sha256"), record.get("size_bytes"))
            if record.get("url") != _url(version, item):
                raise ValueError("Only official GitHub release assets are accepted")
            return item, version
    raise ValueError(f"No compatible installer for {target}/{cpu}. See {GITHUB_URL}/releases")


def update(sci: Path, *, install: bool) -> int:
    with remote(UPDATE_MANIFEST_URL) as response:
        payload = response.read(2_097_153)
    if len(payload) > 2_097_152:
        raise ValueError("Update manifest too large")
    data = json.loads(payload.decode("utf-8-sig"))
    if (not isinstance(data, dict) or data.get("app_id") != "ir_raman_phase_finder"
            or data.get("channel") != "stable"):
        raise ValueError("Not a stable Raman release")
    if _version(data.get("version")) <= _version(APP_VERSION):
        print(f"Raman {APP_VERSION} is up to date.")
        return 0
    asset, version = installer(data, sys.platform, platform.machine())
    if _version(version) <= _version(APP_VERSION):
        print(f"Raman {APP_VERSION} is up to date.")
        return 0
    print(f"Raman {APP_VERSION} -> {version}: {asset.name}")
    if install:
        pool = raman_profile_root(sci) / "updates"
        path = asset.obtain(pool, _url(version, asset))
        if sys.platform == "win32":
            import os
            os.startfile(str(path))
        else:
            subprocess.run(["/usr/bin/open" if sys.platform == "darwin" else "xdg-open", str(path)], check=True)
        print("Installer opened. Confirm the installation in your system.")
    return 0
