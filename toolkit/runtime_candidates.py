"""Discover Sci runtimes and read trusted constraints without importing plugins."""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tomllib

from vibrational_finder.core.app_paths import app_data_root
from vibrational_finder.macos_runtime import apple_silicon_available, native_python_command
from vibrational_finder.runtime_compat import intersection, plugin_constraints, satisfies


def project_config(root: Path) -> dict:
    with (root / "pyproject.toml").open("rb") as stream:
        return tomllib.load(stream)


def _plugin_ranges(frontend: str, legacy: dict):
    if frontend == "core":
        return
    directory = app_data_root() / "plugins"
    if not (directory / "installed.json").is_file():
        return
    from vibrational_finder.plugins import REFERENCE_CODEC_SLOT
    from vibrational_finder.plugins.package_store import PluginStore, PYTHON_RUNTIME, read_installed_manifest
    from vibrational_finder.plugins.permissions import PermissionStore, TRUSTED_PYTHON

    store = PluginStore(directory)
    permissions = PermissionStore(directory)
    try:
        entries = store.installed()
    except (OSError, ValueError, RecursionError):
        return  # The host reports corrupt state and refuses to load its plugins.
    for entry in entries:
        if not entry.enabled:
            continue
        try:
            manifest = read_installed_manifest(entry.path)
        except (OSError, ValueError, RecursionError):
            continue
        if (manifest.runtime != PYTHON_RUNTIME or (entry.id, entry.version) != (manifest.id, manifest.version)
                or not permissions.allowed(manifest.identity, TRUSTED_PYTHON)):
            continue
        if frontend == "tkinter" and (not manifest.contributions or
                any(slot != REFERENCE_CODEC_SLOT for slot, _ in manifest.contributions)):
            continue
        raw = json.loads(manifest.source_bytes)
        if "runtime_requires" not in raw:
            raw["runtime_requires"] = legacy.get(entry.id, {})
        yield entry.id, plugin_constraints(raw)


@dataclass(frozen=True)
class RuntimePolicy:
    python: str
    packages: list[str]
    verified: list[dict]
    plugins: tuple[str, ...]

    def is_verified(self, info: dict) -> bool:
        return any(row and all(info.get(k) == v for k, v in row.items()) for row in self.verified)


def policy(config: dict, frontend: str, requirements: list[str]) -> RuntimePolicy:
    settings = config.get("tool", {}).get("raman", {}).get("runtime", {})
    python = config["project"]["requires-python"]
    packages = list(requirements)
    names = {re.split(r"[<=>!~ ]", req)[0].lower().replace("_", "-"): i
             for i, req in enumerate(packages)}
    plugins = []
    for ident, limits in _plugin_ranges(frontend, settings.get("legacy", {})):
        if not limits:
            continue
        plugins.append(ident)
        for key, spec in limits.items():
            if key == "python":
                python = intersection(f"Python ({ident})", python, spec)
            elif key in names:
                # Only constrain packages already requested by this desktop.
                idx = names[key]
                req = packages[idx]
                name = re.split(r"[<=>!~ ]", req)[0]
                packages[idx] = name + intersection(f"{name} ({ident})", req[len(name):], spec)
            else:
                raise ValueError(f"{ident} needs {key}{spec}. Select the corresponding component or disable this plugin.")
    return RuntimePolicy(python, packages, settings.get("verified-" + frontend, []), tuple(plugins))


def shared_envs(sci: Path):
    """Only public Sci environments; never probe recovery copies or unfinished installs."""
    if not (sci / "env/.installing").exists():
        yield sci / "env"
    if not sci.is_dir():
        return
    native = None
    if sys.platform == "darwin" and ((sci / "env-arm64").is_dir() or (sci / "env-x86_64").is_dir()):
        native = "env-arm64" if apple_silicon_available() else "env-x86_64"
    for folder in sorted(sci.glob("env*")):
        if ((folder.name == native or re.fullmatch(r"env[-_]?3\.?\d{2}", folder.name))
                and not folder.is_symlink() and (folder / "pyvenv.cfg").is_file()
                and not (folder / ".installing").exists()):
            yield folder


def managed_pythons(sci: Path):
    executable = "python.exe" if os.name == "nt" else "bin/python3"
    yield sci / "python" / executable
    for path in sorted((sci / "runtimes").glob("python-3.*")):
        if re.fullmatch(r"python-3\.\d+\.\d+(?:-[a-zA-Z0-9_]+)?", path.name) and not path.is_symlink():
            yield path / executable


def discovered_pythons():
    """Other local Python installations reported by the Windows entry point."""
    for value in os.environ.get("RAMAN_DISCOVERED_PYTHONS", "").split(os.pathsep):
        path = Path(value)
        if (path.is_absolute() and path.name.lower() == "python.exe" and path.is_file()
                and not (path.parent.name.lower() == "scripts" and (path.parent.parent / ".installing").exists())):
            yield path


_METADATA = """
import importlib.metadata as m, json, sys
if len(sys.argv) > 1:
    sys.path.insert(0, sys.argv[1])
info = {"platform": sys.platform, "python": sys.version.split()[0]}
for name in ('numpy','scipy','pybaselines','certifi','pyside6-essentials','pyqtgraph','ramanchada2','pyarrow'):
    try:
        info[name] = m.version(name)
    except m.PackageNotFoundError:
        pass
if 'pyside6-essentials' not in info:
    try:
        info['pyside6-essentials'] = m.version('PySide6')
    except m.PackageNotFoundError:
        pass
print(json.dumps(info))
"""


def environment_info(python: Path, packages=None) -> dict:
    """Cheap preference hint. The selected interpreter still has to pass full imports."""
    try:
        raw = subprocess.check_output(native_python_command(python, "-IB", "-c", _METADATA, *([str(packages)] if packages else [])),
                                      stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def ranked(candidates, rules: RuntimePolicy, stop=None):
    """Stop scanning as soon as a tested combination passes the full probe."""
    fallback = []
    for python in candidates:
        if stop is not None and stop.is_set():
            raise InterruptedError("Setup cancelled")
        if rules.verified and rules.is_verified(environment_info(python)):
            yield python, True
        else:
            fallback.append(python)
    for python in fallback:
        yield python, False


def compatible_seed(seed: Path, sci: Path, rules: RuntimePolicy) -> Path:
    """If a plugin narrows Python, select a suitable local interpreter."""
    def options():
        yield seed
        for path in shared_envs(sci):
            yield path / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        yield from managed_pythons(sci)
        yield from discovered_pythons()

    seen = set()
    for path in options():
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        current = path == Path(sys.executable)
        release = sys.version.split()[0] if current else environment_info(path).get("python", "")
        if not satisfies(release, rules.python):
            continue
        if current or path == seed:
            return path
        try:
            probe = Path(__file__).with_name("seed_probe.py")
            if subprocess.run(native_python_command(path, "-IB", str(probe)), timeout=10,
                              stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
                return path
        except (OSError, subprocess.SubprocessError):
            continue
    raise ValueError(f"No suitable Python {rules.python} for Raman and {', '.join(rules.plugins) or 'its components'}.")
