"""Resolve desktop and trusted plugin requirements in shared Sci environments."""

from contextlib import contextmanager
from dataclasses import replace
from hashlib import file_digest
from itertools import chain
import json
import shutil
import sys
from tempfile import TemporaryDirectory
import os
from pathlib import Path
import re
import subprocess
from time import monotonic

from vibrational_finder.core.cache import app_cache_dir
from vibrational_finder.macos_runtime import native_python_command
from vibrational_finder.runtime_compat import satisfies
from runtime_candidates import (
    RuntimePolicy, compatible_seed, ensure_managed_runtime, environment_info, managed_runtime,
    legacy_packages, manager_can_assemble, manager_environments, policy, project_config, runtime_profile, shared_envs,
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
checked_imports = {"numpy", "scipy", "pybaselines", "certifi", "pyqtgraph", "ase", "cristma", "spglib", *modules}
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
    elif name in checked_imports:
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
    cache = app_cache_dir(create=False)
    env.setdefault("MPLCONFIGDIR", str((cache if sys.platform == "darwin" else cache.parent.parent) / "matplotlib"))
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


def _candidate_roots(sci_root: Path) -> list[Path]:
    return [root for root in shared_envs(sci_root) if _python(root).is_file()]


# Bootstrap selects one verified library set for the final desktop process.
selected_libraries: dict[Path, Path] = {}


def _find_ready(sci_root: Path, frontend: str, rules: RuntimePolicy, *, profile: str | None = None,
                stop=None, log_path=None) -> Path | None:
    preferred = managed_runtime(sci_root, profile or runtime_profile(frontend, rules))
    seen = set()
    candidates = chain((preferred,), map(_python, manager_environments(sci_root)),
                       map(_python, _candidate_roots(sci_root)))
    for python in candidates:
        if python is None or python in seen or not python.is_file():
            continue
        seen.add(python)
        selected_libraries.pop(python, None)
        if _probe(python, rules.packages, frontend, python_range=rules.python, stop=stop, log_path=log_path):
            return python
        if rules.packages and (libraries := legacy_packages(sci_root, python)):
            if _probe(python, rules.packages, frontend, python_range=rules.python,
                      stop=stop, log_path=log_path, packages=libraries):
                selected_libraries[python] = libraries
                return python
    return None


def find_ready_runtime(app_root: Path, sci_root: Path, frontend: str, *, features=None, log_path=None,
                       allow_optional_missing=False) -> Path | None:
    rules = _policy(app_root, frontend, features)
    ready = _find_ready(sci_root, frontend, rules, log_path=log_path)
    if ready or not allow_optional_missing:
        return ready
    # On a normal launch, try all complete environments first. Preserve the
    # user's saved components so the next run can use restored readers again.
    optional = {"ramanchada2", "pyarrow"}
    if frontend == "qt":
        optional.add("pybaselines")  # Qt preprocessing has a SciPy fallback.
    optional -= rules.plugin_requirements
    required = [r for r in rules.packages if re.split(r"[<=>!~ ]", r)[0].lower() not in optional]
    if required == rules.packages:
        return None
    ready = _find_ready(sci_root, frontend, replace(rules, packages=required),
                        profile=runtime_profile(frontend, rules), log_path=log_path)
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


def _create_shared_env(seed: Path, sci_root: Path, rules: RuntimePolicy, log_path: Path, stop) -> Path:
    base = compatible_seed(seed, sci_root, rules)
    info = environment_info(base)
    python_version = info.get("python", "")
    if not satisfies(python_version, rules.python):
        raise ValueError("Could not determine the base Python version for the shared Sci environment.")
    root = sci_root / "env"
    if root.exists() or root.is_symlink():
        if sys.platform == "darwin":
            raise ValueError("Sci/env is unavailable or incompatible. Select a compatible runtime in Sci Manager.")
        root = sci_root / ("env-" + "".join(python_version.split(".")[:2]))
    root.mkdir()
    marker = root / ".installing"
    marker.touch()
    try:
        _run([str(base), "-m", "venv", str(root)], log_path, stop=stop)
    except BaseException:
        _discard_new_env(root, sci_root)
        raise
    return root


def _discard_new_env(root: Path, sci_root: Path) -> None:
    if (root.resolve().parent == sci_root.resolve() and not root.is_symlink()
            and (root / ".installing").is_file()):
        shutil.rmtree(root)


def _pip_options(app_root: Path, sci_root: Path, wheelhouse: Path | None):
    offline = os.environ.get("IR_RAMAN_OFFLINE", "").strip().casefold() in {"1", "true", "yes", "on"}
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("PIP_", "PYTHON"))}
    if sys.platform == "darwin":
        env["PIP_REQUIRE_VIRTUALENV"] = "1"
        env["PIP_CACHE_DIR"] = str(app_cache_dir(create=False) / "pip")
    env["PIP_CONFIG_FILE"] = os.devnull
    args = ["--no-input", "--disable-pip-version-check", "--timeout", "60", "--retries", "3", "--only-binary=:all:"]
    bundled_wheels = app_root / "Vibrational_Finder" / "vibrational_finder" / "resources"
    if wheelhouse and not wheelhouse.is_dir():
        raise ValueError(f"Local wheelhouse not found: {wheelhouse}")
    for directory in (wheelhouse, bundled_wheels, sci_root / "wheels", sci_root / "env" / "wheels"):
        if directory is not None and directory.is_dir():
            args += ["--find-links", str(directory.resolve())]
    if offline or wheelhouse:
        args.append("--no-index")
    else:
        args += ["--index-url", "https://pypi.org/simple"]
    return args, env


def _install_missing(python: Path, packages: list[str], *, app_root: Path, sci_root: Path, log_path: Path,
                     wheelhouse: Path | None, report, stop) -> None:
    installed = environment_info(python)
    if "python" not in installed:
        raise ValueError("Could not read the shared Sci environment.")
    options, env = _pip_options(app_root, sci_root, wheelhouse)
    if sys.platform == "darwin" and "--no-index" not in options and any(
            re.split(r"[<=>!~ ]", req)[0].lower() == "ramanchada2" for req in packages):
        # The Bruker reader is pure Python, distributed on PyPI only as source.
        options.append("--no-binary=brukeropusreader")
    args = [str(python), "-m", "pip", "install", *options]
    report("pip")
    with TemporaryDirectory(dir=log_path.parent) as stage:
        plan = Path(stage) / "plan.json"
        _run([*args, "--dry-run", "--report", str(plan), "--", *packages],
             log_path, env=env, stop=stop, report=report)
        missing = []
        conflicts = []
        for row in json.loads(plan.read_text(encoding="utf-8"))["install"]:
            name, version = row["metadata"]["name"], row["metadata"]["version"]
            current = installed.get(re.sub(r"[-_.]+", "-", name.lower()))
            if current is None:
                missing.append(f"{name}=={version}")
            elif current != version:
                conflicts.append(f"{name} {current} → {version}")
        if conflicts:
            raise ValueError("The requested packages conflict with the shared Sci environment: "
                             + ", ".join(conflicts))
        if not missing:
            raise ValueError("The shared Sci packages are present but failed their import check.")
        _run([*args, "--no-deps", "--no-compile", "--", *missing],
             log_path, env=env, stop=stop, report=report)


def _wheel_lock(wheels: Path, lock: Path, sci_root: Path) -> None:
    lines = {}
    for file in sorted(wheels.glob("*.whl")):
        name, version, _ = file.name.split("-", 2)
        name = re.sub(r"[-_.]+", "-", name.lower())
        if (not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name)
                or not re.fullmatch(r"[0-9][A-Za-z0-9.!+_]*", version) or name in lines):
            raise ValueError(f"Cannot lock the resolved wheel {file.name}.")
        with file.open("rb") as source:
            digest = file_digest(source, "sha256").hexdigest()
        lines[name] = f"{name}=={version} --hash=sha256:{digest}"
    if not lines:
        raise ValueError("No wheels were resolved for the Sci Manager profile.")
    lock.write_text("\n".join(lines[name] for name in sorted(lines)) + "\n", encoding="ascii")
    cache = sci_root.resolve() / "wheels"
    if cache.resolve() == cache:
        try:
            cache.mkdir(parents=True, exist_ok=True)
        except OSError:
            return
        for file in wheels.glob("*.whl"):
            try:
                (cache / file.name).hardlink_to(file)
            except OSError:
                # The staged wheel remains available if this cache is on another volume.
                continue


def _prepare_managed(seed: Path, app_root: Path, sci_root: Path, frontend: str, rules: RuntimePolicy, *,
                     profile: str, log_path: Path, wheelhouse: Path | None, report, stop) -> Path:
    base = compatible_seed(seed, sci_root, rules)
    info = environment_info(base)
    version = info.get("python", "")
    if not satisfies(version, rules.python):
        raise ValueError("Could not determine the Python release for Sci Manager.")
    needs_tk = frontend == "tkinter"
    if not rules.packages:
        report("manager")
        python = ensure_managed_runtime(sci_root, profile, base, version, needs_tk=needs_tk)
    else:
        with TemporaryDirectory(dir=log_path.parent, prefix="sci-manager-") as temp:
            work = Path(temp)
            wheels = work / "wheels"
            wheels.mkdir()
            lock = work / "requirements.lock"
            resolver = base
            if "pip" not in info:
                env = work / "resolver"
                _run([str(base), "-m", "venv", str(env)], log_path, stop=stop)
                resolver = _python(env)
            report("pip")
            options, env = _pip_options(app_root, sci_root, wheelhouse)
            # Resolve the full dependency graph for the pinned Python release,
            # including packages already present in the resolver's interpreter.
            _run([str(resolver), "-m", "pip", "download", "--no-cache-dir", "--dest", str(wheels),
                  *options, "--", *rules.packages], log_path, env=env, stop=stop, report=report)
            _wheel_lock(wheels, lock, sci_root)
            report("manager")
            python = ensure_managed_runtime(sci_root, profile, base, version, needs_tk=needs_tk, lock=lock, wheels=wheels)
    report("verify")
    if not _probe(python, rules.packages, frontend, python_range=rules.python, stop=stop, log_path=log_path):
        raise ValueError("The Sci Manager profile failed Raman's dependency check.")
    return python


def prepare_runtime(
    seed: Path, *, app_root: Path, sci_root: Path, frontend: str,
    log_path: Path, wheelhouse: Path | None = None,
    features: set[str] | None = None, report=lambda step: None, stop=None, prefer_manager: bool = False,
) -> Path:
    """Reuse a complete Sci environment or install only its missing packages."""
    rules = _policy(app_root, frontend, features)
    if frontend == "tkinter" and features is None and not rules.plugins:
        rules = replace(rules, packages=[])
    profile = runtime_profile(frontend, rules)
    ready = _find_ready(sci_root, frontend, rules, profile=profile, stop=stop, log_path=log_path)
    if (prefer_manager or ready is None) and manager_can_assemble(sci_root, profile):
        if ready is not None and ready == managed_runtime(sci_root, profile):
            return ready
        log_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            return _prepare_managed(seed, app_root, sci_root, frontend, rules, profile=profile,
                                    log_path=log_path, wheelhouse=wheelhouse, report=report, stop=stop)
        except InterruptedError:
            raise
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            with log_path.open("a", encoding="utf-8") as log:
                print(f"Could not prepare profile {profile} with Sci Manager: {exc}", file=log)
            if ready is None and rules.packages:
                raise ValueError(f"Sci Manager could not prepare {profile}: {exc}") from exc
    if ready:
        return ready
    if frontend == "tkinter" and not rules.packages:
        return compatible_seed(seed, sci_root, rules)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    sci_root.mkdir(parents=True, exist_ok=True)
    try:
        with _setup_lock(log_path.parent if sys.platform == "darwin" else sci_root):
            created = None
            try:
                # Other shared environments can be reused, but are never pip targets on macOS.
                candidates = (_python(root) for root in _candidate_roots(sci_root)
                              if sys.platform != "darwin" or root == sci_root / "env")
                python = next((path for path in candidates
                               if satisfies(environment_info(path).get("python", ""), rules.python)), None)
                if python is None:
                    created = _create_shared_env(seed, sci_root, rules, log_path, stop)
                    python = _python(created)
                if not _probe(python, rules.packages, frontend, python_range=rules.python,
                              stop=stop, log_path=log_path):
                    _install_missing(python, rules.packages, app_root=app_root, sci_root=sci_root,
                                     log_path=log_path, wheelhouse=wheelhouse,
                                     report=report, stop=stop)
                    report("verify")
                    if not _probe(python, rules.packages, frontend, python_range=rules.python,
                                  stop=stop, log_path=log_path):
                        raise ValueError("The shared Sci environment failed its dependency check.")
                if created is not None:
                    (created / ".installing").unlink()
                return python
            finally:
                if created is not None:
                    _discard_new_env(created, sci_root)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise ValueError(f"Could not prepare the shared Sci environment: {exc}. See {log_path}.") from exc
