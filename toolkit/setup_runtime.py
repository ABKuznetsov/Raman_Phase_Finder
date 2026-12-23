"""Prepare Raman dependencies without modifying a shared Python environment."""

from contextlib import contextmanager
from functools import lru_cache
import json
import shutil
from tempfile import TemporaryDirectory
import os
from pathlib import Path
import re
import subprocess
from time import monotonic
from uuid import uuid4

from vibrational_finder.core.app_paths import raman_profile_root
from vibrational_finder.core.cache import app_cache_dir
from vibrational_finder.macos_runtime import native_python_command
from runtime_candidates import (
    RuntimePolicy, compatible_seed, policy, project_config,
)


_FRONTENDS = {"core", "tkinter", "qt"}
_PROBE_TIMEOUT = 90
_PROBE = """
import importlib, importlib.metadata, json, sys, sysconfig
from importlib.util import find_spec
if sys.argv[5]:
    sys.path.insert(0, sys.argv[5])
sys.path.insert(0, sys.argv[4])
from vibrational_finder.runtime_compat import package_version, satisfies
if not satisfies(sys.version.split()[0], sys.argv[3]):
    raise SystemExit(f"Unsupported Python {sys.version.split()[0]} (requires {sys.argv[3]})")
if sys.platform == "win32" and sysconfig.get_platform() != "win-amd64":
    raise SystemExit("Raman requires Windows x64 Python")
if sys.maxsize <= 2**32 or sysconfig.get_config_var("Py_GIL_DISABLED"):
    raise SystemExit("Raman requires 64-bit Python with the GIL")
import re
modules = {"pyside6": "PySide6.QtCore", "pyside6-essentials": "PySide6.QtWidgets"}
imports = []
for requirement in json.loads(sys.argv[1]):
    name, spec = re.fullmatch(r"([a-zA-Z0-9_.-]+)(.*)", requirement).groups()
    name = name.lower().replace("_", "-")
    try:
        version = package_version(name)
    except importlib.metadata.PackageNotFoundError:
        raise SystemExit(f"Missing package: {requirement}")
    if spec and not satisfies(version, spec):
        raise SystemExit(f"Need {requirement}, found {version}")
    module = modules.get(name, name.replace("-", "_"))
    # Optional instrument readers are loaded lazily.
    if name in {"ramanchada2", "pyarrow"}:
        if find_spec(module) is None:
            raise SystemExit(f"Missing module: {module}")
    else:
        imports.append(module)
# Reject incomplete installs and incompatible versions before expensive imports.
for module in imports:
    importlib.import_module(module)
if 'PySide6.QtWidgets' in imports:
    from PySide6 import QtCore, __version__ as binding
    import shiboken6
    expected = package_version("pyside6-essentials").partition("+")[0]
    if not all(satisfies(v, "==" + expected) for v in (binding, shiboken6.__version__)):
        raise SystemExit("PySide6 and Shiboken versions do not match")
    if QtCore.qVersion().split(".")[:2] != expected.split(".")[:2]:
        raise SystemExit("Incompatible Qt libraries loaded by PySide6")
    from pyqtgraph import PlotWidget, ViewBox, PlotCurveItem, ScatterPlotItem
    from pyqtgraph.Qt import QT_LIB
    if QT_LIB != "PySide6":
        raise SystemExit("pyqtgraph did not load PySide6")
    # Verify the actual renderer imports, not just package metadata. A missing
    # optional renderer archive is handled separately by the launcher.
    from vibrational_finder.apps.distribution import qt_renderer
    from pathlib import Path
    app = Path(sys.argv[4]).parent
    from vibrational_finder.metadata import APP_VERSION
    if (app.parent / "plugins" / f"Raman-qt-{APP_VERSION}.zip").is_file():
        with qt_renderer():
            from vibrational_finder.ui.analysis_windows import SpectroscopyFinderWindow
if sys.argv[2] == "tkinter":
    import tkinter
    tkinter.Tcl().eval("info patchlevel")
"""


def _python(root: Path) -> Path:
    return root / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _policy(app_root: Path, frontend: str, features: set[str] | None = None) -> RuntimePolicy:
    if frontend not in _FRONTENDS:
        raise ValueError(f"Unknown runtime profile: {frontend}")
    config = project_config(app_root)
    project = config["project"]
    requirements = list(project["dependencies"])
    extras = project["optional-dependencies"]
    if features is not None:
        if frontend == "tkinter":
            names = set(features)
            if "scipy" in names:
                names.update({"numpy", "pybaselines", "certifi"})
            requirements = [r for r in requirements if re.split(r"[<=>]", r)[0] in names]
        if frontend == "qt":
            requirements += extras["qt"]
        if "formats" in features:
            requirements += extras["formats"]
    elif frontend == "qt":
        requirements += extras["qt"] + extras["formats"]
    return policy(config, frontend, requirements)


def _requirements(app_root: Path, frontend: str, features: set[str] | None = None) -> list[str]:
    return _policy(app_root, frontend, features).packages


def _probe(python: Path, requirements: list[str], frontend: str, *, python_range=None, stop=None, log_path=None, packages=None) -> bool:

    def diagnostic(detail):
        if log_path is not None:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8") as log:
                print(f"Checking {python}: {detail}", file=log)

    if stop is not None and stop.is_set():
        raise InterruptedError("Setup cancelled")
    if python_range is None:
        python_range = project_config(Path(__file__).resolve().parents[1])["project"]["requires-python"]
    # pybaselines can trigger Numba compilation at import time. Keep its
    # cache in the Raman profile even when the shared environment is read-only.
    env = os.environ.copy()
    if frontend == "qt":
        env["PYQTGRAPH_QT_LIB"] = "PySide6"
    env.setdefault("MPLCONFIGDIR", str(app_cache_dir(create=False).parent.parent / "matplotlib"))
    env.setdefault("NUMBA_CACHE_DIR", str(app_cache_dir(create=False) / "numba"))
    try:
        process = subprocess.Popen(
            native_python_command(python, "-IB", "-c", _PROBE, json.dumps(requirements), frontend, python_range,
                                  str(Path(__file__).resolve().parents[1] / "Vibrational_Finder"), str(packages or "")),
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
    except OSError as exc:
        diagnostic(exc)
        return False
    with process:
        deadline = monotonic() + _PROBE_TIMEOUT
        while True:
            remaining = deadline - monotonic()
            if remaining <= 0 or (stop is not None and stop.is_set()):
                process.kill()
                process.communicate()
                if stop is not None and stop.is_set():
                    raise InterruptedError("Setup cancelled")
                # A cold native import is not evidence that packages are missing.
                message = "Environment check timed out. Retry to recheck the installed packages."
                diagnostic(message)
                raise ValueError(message)
            try:
                _, errors = process.communicate(timeout=min(.2, remaining) if stop is not None else remaining)
                break
            except subprocess.TimeoutExpired:
                continue
        if process.returncode:
            diagnostic(errors.decode("utf-8", "replace").strip()[-1500:] or f"exit {process.returncode}")
            return False
        return True


def _candidate_roots(app_root: Path, sci_root: Path, frontend: str):
    shared = sci_root / "env"
    return [shared] if _python(shared).is_file() and not (shared / ".installing").exists() else []


@lru_cache(maxsize=32)
def _platform_key(python):
    script = "import sys,platform;print(sys.implementation.cache_tag+'-'+platform.machine())"
    key = subprocess.check_output(native_python_command(python, "-IB", "-c", script),
                                  text=True, timeout=10).strip()
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", key):
        raise ValueError("Invalid Python platform")
    return key


def _pool(sci, python):
    return raman_profile_root(sci) / "packages" / _platform_key(python)


def active_packages(sci, python):
    if not (raman_profile_root(sci) / "packages").is_dir():
        return None
    pool = _pool(sci, python)
    try:
        name = (pool / "active").read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return None
    if re.fullmatch(r"lib-[0-9a-f]{32}", name) and (pool / name).is_dir():
        return pool / name
    return None


def _legacy_packages(sci, python, frontend):
    """Only import packages from the previously selected, matching Python ABI."""
    old = sci / "raman-runtimes" / frontend
    roots = []
    for location in (old, raman_profile_root(sci) / "runtimes" / frontend):
        try:
            name = (location / "active").read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            continue
        if re.fullmatch(r"env-[0-9a-f]{32}", name):
            roots.append(location / name)
    if frontend == "tkinter":
        roots.append(sci / "raman-tk-env")
    for root in roots:
        if root.is_symlink() or (root / ".installing").exists():
            continue
        try:
            config = (root / "pyvenv.cfg").read_text(encoding="utf-8")
        except OSError:
            continue
        version = re.search(r"(?m)^version = (\d+)\.(\d+)", config)
        if not version or not _platform_key(python).startswith("cpython-" + "".join(version.groups()) + "-"):
            continue
        path = root / ("Lib" if os.name == "nt" else "lib/python" + ".".join(version.groups())) / "site-packages"
        if path.is_dir() and not path.is_symlink():
            return path
    return None


_COPY = """
import importlib.metadata as md, pathlib, shutil, sys
source, dest = map(pathlib.Path, sys.argv[1:])
source = source.resolve()
for dist in md.distributions(path=[str(source)]):
    name = dist.metadata['Name']
    if not name or name.lower() in {'pip', 'setuptools', 'wheel'}:
        continue
    try:
        shared = md.version(name)
    except md.PackageNotFoundError:
        pass
    else:
        # The legacy Raman instrument reader requires pandas 2.x.
        if not (name.lower() == 'pandas' and dist.version.startswith('2.') and not shared.startswith('2.')):
            continue
    for rel in dist.files or ():
        if rel.is_absolute() or '..' in rel.parts or '__pycache__' in rel.parts or rel.suffix in ('.pth', '.pyc'):
            continue
        original = source / rel
        if not original.is_file() or original.is_symlink() or not original.resolve().is_relative_to(source):
            continue
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(original, target)
"""


def _migrate_packages(sci, python, frontend, rules, log_path, stop):
    if active_packages(sci, python) or not log_path or not rules.packages:
        return False
    source = _legacy_packages(sci, python, frontend)
    if not source:
        return False
    pool = _pool(sci, python)
    pool.mkdir(parents=True, exist_ok=True)
    target = pool / ("lib-" + uuid4().hex)
    try:
        with _setup_lock(pool):
            if active_packages(sci, python):
                return False
            target.mkdir()
            _run([str(python), "-c", _COPY, str(source), str(target)], log_path, stop=stop)
            if _probe(python, rules.packages, frontend, python_range=rules.python,
                      stop=stop, log_path=log_path, packages=target):
                _activate(target)
                return True
    except (OSError, subprocess.CalledProcessError) as exc:
        with log_path.open("a", encoding="utf-8") as log:
            print(f"Could not reuse legacy libraries: {exc}", file=log)
    finally:
        if target.is_dir() and active_packages(sci, python) != target:
            shutil.rmtree(target)
    return False


def _find_ready(app_root: Path, sci_root: Path, frontend: str, rules: RuntimePolicy,
                *, stop=None, log_path=None, seed=None) -> Path | None:
    paths = [_python(root) for root in _candidate_roots(app_root, sci_root, frontend)]
    if not paths and seed:
        paths.append(seed)
    for python in paths:
        if _probe(python, rules.packages, frontend, python_range=rules.python, stop=stop,
                  log_path=log_path, packages=active_packages(sci_root, python)):
            return python
        if _migrate_packages(sci_root, python, frontend, rules, log_path, stop):
            return python
    return None


def find_ready_runtime(app_root: Path, sci_root: Path, frontend: str, *, features=None, log_path=None,
                       seed=None, allow_optional_missing=False) -> Path | None:
    rules = _policy(app_root, frontend, features)
    ready = _find_ready(app_root, sci_root, frontend, rules, log_path=log_path, seed=seed)
    if ready or not allow_optional_missing:
        return ready
    # On a normal launch, try all complete environments first. Preserve the
    # user's saved components so the next run can use restored readers again.
    optional = {"ramanchada2", "pyarrow"}
    if frontend == "qt":
        optional.add("pybaselines")  # Qt preprocessing has a SciPy fallback.
    required = [r for r in rules.packages if re.split(r"[<=>!~ ]", r)[0].lower() not in optional]
    if required == rules.packages:
        return None
    from dataclasses import replace
    ready = _find_ready(app_root, sci_root, frontend, replace(rules, packages=required),
                        log_path=log_path, seed=seed)
    if ready and log_path:
        with log_path.open("a", encoding="utf-8") as log:
            print("Using existing runtime with optional imports deferred. Run --configure for all features.", file=log)
    return ready


def _pip_progress(line):
    """Report only package names and phases, never index URLs or paths."""
    line = line.strip()
    if line.startswith("Installing collected packages:"):
        return "install"
    if line.startswith("Successfully installed "):
        return "verify"
    if line.startswith("Installing build dependencies"):
        return "build"
    match = re.match(r"(Collecting|Downloading|Using cached|Building wheel for) ([A-Za-z0-9][A-Za-z0-9_.-]*)", line)
    if not match:
        return None
    action, filename = match.groups()
    package = re.split(r"-(?=[0-9])", filename, maxsplit=1)[0][:55]
    phase = {"Collecting": "resolve", "Downloading": "download", "Using cached": "cached",
             "Building wheel for": "build"}[action]
    if filename.endswith(".metadata"):
        phase = "resolve"
    return phase, package


def _run(command: list[str], log_path: Path, *, env=None, stop=None, report=None) -> None:
    offset = log_path.stat().st_size if log_path.exists() else 0
    with log_path.open("ab") as log, log_path.open("rb") as reader, subprocess.Popen(
        native_python_command(Path(command[0]), "-IB", "-u", *command[1:]),
        env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
    ) as process:
        reader.seek(offset)
        while process.poll() is None:
            if report and not (stop and stop.is_set()):
                latest = None
                for line in reader.readlines(65536):
                    latest = _pip_progress(line.decode("utf-8", "replace")) or latest
                if latest:
                    try:
                        report(latest)
                    except InterruptedError:
                        if not stop or not stop.is_set():
                            raise
            if stop is None:
                process.wait()
            elif stop.wait(.15):
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                raise InterruptedError("Setup cancelled")
        if process.returncode:
            raise subprocess.CalledProcessError(process.returncode, command)


@contextmanager
def _setup_lock(pool: Path):
    with (pool / "setup.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Closing the file releases the OS lock even after an interrupted setup.
        yield


def _activate(target: Path) -> None:
    pointer = target.parent / f"active-{uuid4().hex}.tmp"
    pointer.write_text(target.name, encoding="ascii")
    pointer.replace(target.parent / "active")


def activate_runtime(target: Path) -> None:
    """Select a verified library directory after the user accepts setup."""
    with _setup_lock(target.parent):
        _activate(target)


def prepare_runtime(
    seed: Path, *, app_root: Path, sci_root: Path, frontend: str,
    log_path: Path, wheelhouse: Path | None = None,
    features: set[str] | None = None, report=lambda step: None, stop=None, defer_activation=None,
) -> Path:
    """Use one Sci interpreter and install only Raman's missing libraries locally."""
    rules = _policy(app_root, frontend, features)
    if frontend == "tkinter" and (features is None or not rules.packages):
        return compatible_seed(seed, sci_root, rules)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    ready = _find_ready(app_root, sci_root, frontend, rules, stop=stop, log_path=log_path, seed=seed)
    if ready:
        return ready
    shared = _candidate_roots(app_root, sci_root, frontend)
    python = compatible_seed(_python(shared[0]) if shared else seed, sci_root, rules)
    pool = _pool(sci_root, python)
    pool.mkdir(parents=True, exist_ok=True)
    target = pool / ("lib-" + uuid4().hex)
    offline = os.environ.get("IR_RAMAN_OFFLINE", "").strip().casefold() in {"1", "true", "yes", "on"}
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("PIP_", "PYTHON"))}
    env["PIP_CONFIG_FILE"] = os.devnull
    args = [str(python), "-m", "pip", "install", "--no-input", "--disable-pip-version-check",
            "--no-cache-dir", "--timeout", "60", "--retries", "3", "--prefer-binary"]
    if wheelhouse:
        if not wheelhouse.is_dir():
            raise ValueError(f"Local wheelhouse not found: {wheelhouse}")
        args += ["--no-index", "--only-binary=:all:", "--find-links", str(wheelhouse.resolve())]
    elif offline:
        raise ValueError("Offline setup needs a local wheelhouse (RAMAN_RUNTIME_WHEELHOUSE).")
    committed = False
    try:
        with _setup_lock(pool):
            report("pip")
            # Resolve against Sci first. A plain --target would download Qt and NumPy
            # again even when the shared interpreter already provides them.
            with TemporaryDirectory(dir=pool) as stage:
                plan = Path(stage) / "plan.json"
                _run([*args, "--dry-run", "--report", str(plan), "--", *rules.packages],
                     log_path, env=env, stop=stop, report=report)
                missing = [row["metadata"]["name"] + "==" + row["metadata"]["version"]
                           for row in json.loads(plan.read_text(encoding="utf-8"))["install"]]
                if not missing:
                    raise ValueError("The Sci packages are present but failed their import check.")
                _run([*args, "--target", str(target), "--no-deps", "--no-compile", "--", *missing],
                     log_path, env=env, stop=stop, report=report)
            report("verify")
            if not _probe(python, rules.packages, frontend, python_range=rules.python,
                          stop=stop, log_path=log_path, packages=target):
                raise ValueError("The new libraries failed their dependency check.")
            if stop is not None and stop.is_set():
                raise InterruptedError("Setup cancelled")
            if defer_activation is None:
                _activate(target)
            else:
                defer_activation(target)
            committed = True
            return python
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise ValueError(f"Could not prepare {frontend} libraries: {exc}. See {log_path}.") from exc
    finally:
        if not committed and target.is_dir():
            shutil.rmtree(target)
