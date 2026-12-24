"""Cross-platform release checks and handoff to the native installer."""
import json
from pathlib import Path
import platform
import sys

from vibrational_finder.apps.distribution import remote
from vibrational_finder.core.app_paths import raman_profile_root
from vibrational_finder.metadata import APP_VERSION, UPDATE_MANIFEST_URL
from vibrational_finder.native_updates import _url, _version, installer, launch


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
        launch(path)
        print("Installer opened. Confirm the installation in your system.")
    return 0
