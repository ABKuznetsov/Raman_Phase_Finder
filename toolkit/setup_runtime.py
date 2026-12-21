"""Prepare Raman dependencies without modifying a shared Python environment."""

from contextlib import contextmanager
from itertools import chain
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
    RuntimePolicy, compatible_seed, discovered_pythons, managed_pythons, policy, project_config,
    ranked, shared_envs,
)


_LEGACY_DIR = {"core": "raman-core-env", "tkinter": "raman-tk-env", "qt": "env"}
_PROBE_TIMEOUT = 90
_PROBE = """
import importlib, importlib.metadata, json, sys, sysconfig
from importlib.util import find_spec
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
    if frontend not in _LEGACY_DIR:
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


def _probe(python: Path, requirements: list[str], frontend: str, *, python_range=None, stop=None, log_path=None) -> bool:
    import json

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
    env.setdefault("NUMBA_CACHE_DIR", str(app_cache_dir(create=False) / "numba"))
    try:
        process = subprocess.Popen(
            native_python_command(python, "-IB", "-c", _PROBE, json.dumps(requirements), frontend, python_range,
                                  str(Path(__file__).resolve().parents[1] / "Vibrational_Finder")),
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


def _runtime_pool(sci_root: Path, frontend: str) -> Path:
    if os.name == "nt":
        return raman_profile_root(sci_root) / "runtimes" / frontend
    return sci_root / "raman-runtimes" / frontend


def _active_root(sci_root: Path, frontend: str) -> Path | None:
    pool = _runtime_pool(sci_root, frontend)
    # Existing venvs contain absolute paths. Reuse them without relocating them.
    if os.name == "nt" and not (pool / "active").is_file():
        pool = sci_root / "raman-runtimes" / frontend
    try:
        active = (pool / "active").read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        active = ""
    return pool / active if re.fullmatch(r"env-[0-9a-f]{32}", active) else None


def _candidate_roots(app_root: Path, sci_root: Path, frontend: str):
    candidates = list(shared_envs(sci_root))
    active = _active_root(sci_root, frontend)
    if active:
        candidates.append(active)
    candidates.append(sci_root / _LEGACY_DIR[frontend])
    if frontend == "qt":
        candidates.append(app_root / ".venv")
    pool = _runtime_pool(sci_root, frontend)
    if pool.is_dir():
        # A previous setup may have finished verification without being activated.
        candidates.extend(sorted((p for p in pool.iterdir() if re.fullmatch(r"env-[0-9a-f]{32}", p.name)
                                  and not p.is_symlink() and (p / "pyvenv.cfg").is_file()),
                                 key=lambda p: p.stat().st_mtime_ns, reverse=True))
    return [p for p in dict.fromkeys(candidates) if _python(p).is_file() and not (p / ".installing").exists()]


def _find_ready(app_root: Path, sci_root: Path, frontend: str, rules: RuntimePolicy,
                *, stop=None, log_path=None, checked=None, seed=None) -> Path | None:
    roots = _candidate_roots(app_root, sci_root, frontend)
    paths = [*map(_python, roots), *managed_pythons(sci_root)]
    if seed:
        paths.append(seed)
    paths.extend(discovered_pythons())
    # A verified release is a preference *within* a pool. A working public
    # Sci environment takes precedence over any private build or seed.
    public = {_python(root) for root in shared_envs(sci_root)}
    candidates = [p for p in dict.fromkeys(paths) if p.is_file() and (checked is None or p not in checked)]
    shared = ranked((p for p in candidates if p in public), rules, stop)
    alternatives = ranked((p for p in candidates if p not in public), rules, stop)
    timeout = None
    for python, verified in chain(shared, alternatives):
        if checked is not None:
            checked.add(python)
        try:
            passed = _probe(python, rules.packages, frontend, python_range=rules.python,
                            stop=stop, log_path=log_path)
        except ValueError as exc:
            # A stalled import must not block a healthy alternative or trigger pip.
            timeout = exc
            continue
        if passed:
            if log_path is not None:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                with log_path.open("a", encoding="utf-8") as log:
                    tier = "verified" if verified else "compatible"
                    print(f"Selected {frontend} ({tier}) {python} | Python {rules.python} | plugins {rules.plugins}", file=log)
            return python
    if timeout:
        raise timeout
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
    """Commit a verified environment only after the wizard accepts completion."""
    with _setup_lock(target.parent):
        _activate(target)


def prepare_runtime(
    seed: Path, *, app_root: Path, sci_root: Path, frontend: str,
    log_path: Path, wheelhouse: Path | None = None,
    features: set[str] | None = None, report=lambda step: None, stop=None, defer_activation=None,
) -> Path:
    """Reuse a compatible environment, or prepare and activate a private one."""
    rules = _policy(app_root, frontend, features)
    requirements = rules.packages
    if frontend == "tkinter" and (features is None or not requirements):
        # _tk_seed already verified the Tcl interpreter. No pip on the basic path.
        return compatible_seed(seed, sci_root, rules)
    pool = _runtime_pool(sci_root, frontend)
    checked = set()
    def ready():
        return _find_ready(app_root, sci_root, frontend, rules, stop=stop,
                           log_path=log_path, checked=checked, seed=seed)

    def publish(target):
        if stop is not None and stop.is_set():
            raise InterruptedError("Setup cancelled")
        if defer_activation is None:
            _activate(target)
        else:
            defer_activation(target)
        return _python(target)

    def reuse(python):
        # Only a previously staged private environment needs an active pointer.
        target = python.parent.parent
        if (target.parent == pool and re.fullmatch(r"env-[0-9a-f]{32}", target.name)
                and target != _active_root(sci_root, frontend)):
            return publish(target)
        return python

    existing = ready()
    if existing is not None:
        return reuse(existing)
    offline = os.environ.get("IR_RAMAN_OFFLINE", "").strip().casefold() in {"1", "true", "yes", "on"}
    missing_wheels = "Offline setup needs a local wheelhouse (RAMAN_RUNTIME_WHEELHOUSE)."
    if not pool.exists() and wheelhouse is None and offline:
        raise ValueError(missing_wheels)
    pool.mkdir(parents=True, exist_ok=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with _setup_lock(pool):
            existing = ready()  # a concurrent launcher may have changed the active pointer
            if existing is not None:
                return reuse(existing)
            if wheelhouse is None and offline:
                raise ValueError(missing_wheels)
            if wheelhouse is not None and not wheelhouse.is_dir():
                raise ValueError(f"Local wheelhouse not found: {wheelhouse}")
            seed = compatible_seed(seed, sci_root, rules)
            token = uuid4().hex
            target = pool / f"env-{token}"
            python = _python(target)
            # User pip config can set target, root or prefix outside this venv.
            env = {key: value for key, value in os.environ.items()
                   if not key.upper().startswith("PIP_")
                   and key.upper() not in {"PYTHONPATH", "PYTHONHOME", "PYTHONUSERBASE"}}
            env["PIP_CONFIG_FILE"] = os.devnull
            print(f"Preparing Raman runtime: {frontend}. Setup log: {log_path}", flush=True)
            with log_path.open("a", encoding="utf-8") as log:
                print(f"Creating venv at {target}", file=log)
            report("venv")
            _run([str(seed), "-m", "venv", str(target)], log_path, env=env, stop=stop)
            installing = target / ".installing"
            installing.touch()
            command = [str(python), "-m", "pip", "install", "--no-input", "--disable-pip-version-check",
                       "--timeout", "60", "--retries", "3", "--prefer-binary"]
            if wheelhouse is not None:
                command += ["--no-index", "--only-binary=:all:", "--find-links", str(wheelhouse.resolve())]
            with log_path.open("a", encoding="utf-8") as log:
                print("Installing Raman Phase Finder requirements...", file=log)
            report("pip")
            _run([*command, "--", *requirements], log_path, env=env, stop=stop, report=report)
            report("verify")
            if not _probe(python, requirements, frontend, python_range=rules.python, stop=stop, log_path=log_path):
                raise ValueError("The new environment failed its dependency check.")
            installing.unlink()
            return publish(target)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise ValueError(f"Could not prepare {frontend} runtime: {exc}. See {log_path}.") from exc
