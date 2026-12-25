"""Discover Sci runtimes and read trusted constraints without importing plugins."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tomllib

from vibrational_finder.core.app_paths import app_data_root, raman_profile_root
from vibrational_finder.macos_runtime import apple_silicon_available, native_python_command
from vibrational_finder.metadata import HOST_VERSION as APP_VERSION
from vibrational_finder.runtime_compat import intersection, plugin_constraints, satisfies


def project_config(root: Path) -> dict:
    with (root / "pyproject.toml").open("rb") as stream:
        return tomllib.load(stream)


def _plugin_ranges(frontend: str, legacy: dict):
    from vibrational_finder.plugins import REFERENCE_CODEC_SLOT
    from vibrational_finder.plugins.package_store import (
        BACKGROUND_WORKER_RUNTIME, NUMERICAL_WORKER_RUNTIMES, PluginStore, PYTHON_RUNTIME, read_installed_manifest,
    )
    from vibrational_finder.plugins.permissions import PermissionStore, TRUSTED_PYTHON

    root = app_data_root()
    for directory, runtime in ((root / "plugins", None),
                               (root / "plugin-workers" / "background-v1", BACKGROUND_WORKER_RUNTIME)):
        if not (directory / "installed.json").is_file():
            continue
        store = PluginStore(directory, runtime=runtime)
        permissions = PermissionStore(directory)
        try:
            entries = store.installed()
        except (OSError, ValueError, RecursionError):
            continue
        for entry in entries:
            if not entry.enabled:
                continue
            try:
                manifest = read_installed_manifest(entry.path)
            except (OSError, ValueError, RecursionError):
                continue
            if (manifest.runtime not in (PYTHON_RUNTIME, *NUMERICAL_WORKER_RUNTIMES)
                    or (entry.id, entry.version) != (manifest.id, manifest.version)
                    or not permissions.allowed(manifest.identity, TRUSTED_PYTHON)):
                continue
            if frontend != "qt" and manifest.runtime == PYTHON_RUNTIME and (
                not manifest.contributions or any(slot != REFERENCE_CODEC_SLOT for slot, _ in manifest.contributions)
            ):
                continue
            raw = json.loads(manifest.source_bytes)
            raw.setdefault("runtime_requires", legacy.get(entry.id, {}))
            yield entry.id, plugin_constraints(raw)


@dataclass(frozen=True)
class RuntimePolicy:
    python: str
    packages: list[str]
    verified: list[dict]
    plugins: tuple[str, ...]
    plugin_requirements: frozenset[str] = frozenset()

    def is_verified(self, info: dict) -> bool:
        return any(row and all(info.get(k) == v for k, v in row.items()) for row in self.verified)


def policy(config: dict, frontend: str, requirements: list[str]) -> RuntimePolicy:
    settings = config.get("tool", {}).get("raman", {}).get("runtime", {})
    python = config["project"]["requires-python"]
    packages = list(requirements)
    names = {re.split(r"[<=>!~ ]", req)[0].lower().replace("_", "-"): i
             for i, req in enumerate(packages)}
    plugins = []
    plugin_requirements = set()
    for ident, limits in _plugin_ranges(frontend, settings.get("legacy", {})):
        if not limits:
            continue
        plugins.append(ident)
        plugin_requirements.update(limits)
        for key, spec in limits.items():
            if key == "python":
                python = intersection(f"Python ({ident})", python, spec)
            elif key in names:
                idx = names[key]
                req = packages[idx]
                name = re.split(r"[<=>!~ ]", req)[0]
                packages[idx] = name + intersection(f"{name} ({ident})", req[len(name):], spec)
            else:
                names[key] = len(packages)
                packages.append(key + spec)
    return RuntimePolicy(python, packages, settings.get("verified-" + frontend, []), tuple(plugins),
                         frozenset(plugin_requirements))


def legacy_packages(sci: Path, python: Path) -> Path | None:
    """Read the existing 1.0.4 macOS library set only for its original shared ABI."""
    if sys.platform != "darwin" or python != sci / "env/bin/python":
        return None
    base = raman_profile_root(sci) / "packages"
    if not base.is_dir() or base.is_symlink():
        return None
    try:
        script = "import sys,platform;print(sys.implementation.cache_tag+'-'+platform.machine())"
        key = subprocess.check_output(native_python_command(python, "-IB", "-c", script),
                                      text=True, timeout=5).strip()
        if not re.fullmatch(r"cpython-3[0-9]{2}-(arm64|x86_64)", key):
            return None
        pool = base / key
        if pool.is_symlink() or (pool / "active").is_symlink():
            return None
        name = (pool / "active").read_text(encoding="ascii").strip()
        if re.fullmatch(r"lib-[0-9a-f]{32}", name) and not (pool / name).is_symlink() and (pool / name).is_dir():
            return pool / name
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def shared_envs(sci: Path):
    """Only public Sci environments; never probe recovery copies or unfinished installs."""
    if (not (sci / "env").is_symlink() and not (sci / "env/.installing").exists()
            and (sys.platform != "darwin" or (sci / "env/pyvenv.cfg").is_file())):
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


def _manager_executable(sci: Path) -> Path | None:
    configured = os.environ.get("SCI_MANAGER_EXE")
    if configured:
        path = Path(configured)
        return path if path.is_absolute() and path.is_file() else None
    if os.name == "nt":
        candidates = [sci / "bin" / "SciManager.exe"]
        for key, directory in (("LOCALAPPDATA", "Programs/Sci Manager"), ("ProgramFiles", "Sci Manager")):
            if value := os.environ.get(key):
                candidates.append(Path(value) / directory / "SciManager.exe")
    elif sys.platform == "darwin":
        candidates = [prefix / "Sci Manager.app/Contents/MacOS/SciManager"
                      for prefix in (Path("/Applications"), Path.home() / "Applications")]
    else:
        return None
    return next((path for path in candidates if path.is_file()), None)


def runtime_profile(frontend: str, rules: RuntimePolicy) -> str:
    name = "tk" if frontend == "tkinter" else frontend
    if name == "tk" and not rules.packages and not rules.plugin_requirements:
        return name
    request = json.dumps([rules.python, sorted(rules.packages)], separators=(",", ":"))
    return f"{name}-{sha256(request.encode()).hexdigest()[:16]}"


def _manager_request(sci: Path, args: list[str], *, timeout: int):
    manager = _manager_executable(sci)
    if manager is None:
        return None
    return subprocess.run([str(manager), *args], stdin=subprocess.DEVNULL, capture_output=True,
                          env={**os.environ, "SCI_MANAGER_ROOT": str(sci.resolve())}, timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False)


def _runtime_args(command: str, profile: str) -> list[str]:
    args = [command, "raman", "--release", APP_VERSION]
    if os.name == "nt":
        args += ["--profile", profile]
    return args


@lru_cache(maxsize=8)
def _resolve_runtime(sci: Path, profile: str):
    try:
        return _manager_request(sci, _runtime_args("--resolve-runtime", profile), timeout=8)
    except (OSError, subprocess.SubprocessError):
        return None


def _sci_interpreter(sci: Path, value) -> Path | None:
    if isinstance(value, str):
        path = Path(value)
        if os.name == "nt" and (path.name.lower() != "python.exe" or path.is_symlink()):
            return None
        if path.is_absolute() and path.is_file() and path.parent.resolve().is_relative_to(sci.resolve()):
            return path
    return None


def _runtime_interpreter(sci: Path, output: bytes, profile: str, release: str = APP_VERSION) -> Path | None:
    response = json.loads(output)
    if not isinstance(response, dict):
        return None
    if os.name == "nt" and (response.get("application"), response.get("release"), response.get("profile")) != (
        "raman", release, profile,
    ):
        return None
    if sys.platform == "darwin":
        if (response.get("schema"), response.get("application"), response.get("release")) != (1, "raman", APP_VERSION):
            return None
        environment = response.get("environment")
        if (not isinstance(environment, str) or not isinstance(response.get("pythonConstraint"), str)
                or not isinstance(response.get("requirements"), list)
                or not all(isinstance(item, str) for item in response["requirements"])
                or not isinstance(response.get("requiresTk", False), bool)):
            return None
        root = Path(environment)
        python = root / "bin/python"
        if (response.get("interpreter") != str(python) or root.is_symlink()
                or not root.resolve().is_relative_to(sci.resolve()) or (root / ".installing").exists()
                or not (root / "pyvenv.cfg").is_file() or not os.access(python, os.X_OK)):
            return None
    return _sci_interpreter(sci, response.get("interpreter"))


def _inherit_windows_profile(sci: Path, profile: str) -> Path | None:
    """Reuse a prior matching profile without writing another binding."""
    registry = sci / "runtime-bindings" / "raman"
    if not registry.is_dir() or registry.resolve() != sci.resolve() / "runtime-bindings" / "raman":
        return None
    for folder in sorted(registry.iterdir(), key=lambda path: path.stat().st_mtime, reverse=True):
        release = folder.name
        if (release == APP_VERSION or not re.fullmatch(r"\d{1,8}\.\d{1,8}\.\d{1,8}", release)
                or tuple(map(int, release.split("."))) >= tuple(map(int, APP_VERSION.split(".")))
                or folder.is_symlink()):
            continue
        path = folder / (profile + ".json")
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 512 * 1024:
            continue
        previous = _manager_request(sci, ["--resolve-runtime", "raman", "--release", release,
                                          "--profile", profile], timeout=8)
        if previous is None or previous.returncode:
            continue
        python = _runtime_interpreter(sci, previous.stdout, profile, release)
        if python is None:
            continue
        # Resolve only. The manager's ensure command would write a new
        # environment and binding outside the shared Sci/env directory.
        return python
    return None


def managed_runtime(sci: Path, profile: str) -> Path | None:
    """Use the matching release and profile returned by Sci Manager."""
    if os.name == "nt" and not any((sci / pool / "raman").is_dir()
                                  for pool in ("runtime-bindings", "app-packages")):
        return None
    try:
        result = _resolve_runtime(sci, profile)
        if result is None:
            return None
        if result.returncode == 0:
            return _runtime_interpreter(sci, result.stdout, profile)
        if result.returncode == 1 and os.name == "nt":
            return _inherit_windows_profile(sci, profile)
        if result.returncode == 64 and os.name == "nt":
            registry = sci / "app-packages" / "raman"
            if any((registry / channel / "active.json").is_file() for channel in ("stable", "beta")):
                result = _manager_request(sci, ["--package-registry"], timeout=8)
                if result is not None and result.returncode == 0:
                    for application in json.loads(result.stdout).get("applications", []):
                        active = application.get("active", {})
                        manifest = active.get("manifest", {})
                        environment = active.get("environmentPath")
                        if manifest.get("id") == "raman" and manifest.get("version") == APP_VERSION and environment:
                            candidate = _sci_interpreter(sci, str(Path(environment) / "Scripts" / "python.exe"))
                            if candidate:
                                return candidate
    except (OSError, ValueError, TypeError, AttributeError, KeyError, subprocess.SubprocessError):
        pass
    return None


def manager_environments(sci: Path):
    """Manager-created environments already present on disk are read-only candidates."""
    if sys.platform == "darwin":
        # macOS bindings are release-specific and resolved by the native manager.
        return
    if _manager_executable(sci) is None:
        return
    for name, stamp in (("managed-envs", "sci-profile.json"), ("env-packages", "sciapp-environment.json")):
        root = sci / name
        if root.is_symlink() or not root.is_dir():
            continue
        for folder in sorted(root.iterdir()):
            if (folder.is_dir() and not folder.is_symlink() and (folder / stamp).is_file()
                    and (folder / "pyvenv.cfg").is_file() and not (folder / ".installing").exists()):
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
import importlib.metadata as m, json, re, sys
if len(sys.argv) > 1:
    sys.path.insert(0, sys.argv[1])
info = {}
for dist in m.distributions():
    name = dist.metadata.get('Name')
    if name and dist.version:
        info.setdefault(re.sub(r'[-_.]+', '-', name.lower()), dist.version)
info.update(platform=sys.platform, python=sys.version.split()[0])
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
