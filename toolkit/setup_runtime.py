"""Resolve desktop and trusted plugin requirements in shared Sci environments."""

from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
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
    RuntimePolicy, compatible_seed, environment_info, policy, project_config, runtime_profile, shared_python, runtime_choices,
)


_FRONTENDS = {"core", "tkinter", "qt"}
_READERS = {"ramanchada2", "pyarrow", "ijson", "rdata"}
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
    if name == "ijson" and sys.platform == "win32":
        imports.append(module)
    elif name in {"ramanchada2", "pyarrow", "ijson", "rdata"}:
        if find_spec(module) is None:
            raise SystemExit(f"Missing module: {module}")
    elif name in checked_imports:
        imports.append(module)
# Reject incomplete installs and incompatible versions before expensive imports.
for module in imports:
    importlib.import_module(module)
if sys.platform == "win32":
    if "numpy" in imports:
        import numpy as np
        np.arange(2, dtype=float)
    if "scipy" in imports:
        from scipy.signal import find_peaks
        from scipy.optimize import linear_sum_assignment
        from scipy.sparse.linalg import spsolve
    if "pybaselines" in imports:
        from pybaselines import Baseline
    if "pybaselines" in imports and "scipy" in imports and "numpy" in imports:
        # Match needs more than importable top-level packages. Exercise the
        # actual sparse baseline solver and peak detector before caching success.
        x = np.arange(64, dtype=float)
        y = np.sin(x) + x * 0.01
        baseline, _ = Baseline(x_data=x, check_finite=False).arpls(y, max_iter=2)
        if not np.isfinite(baseline).all() or not len(find_peaks(y - baseline)[0]):
            raise SystemExit("Failed the Raman peak detection check")
    if "ijson" in imports:
        import ijson, io
        if list(ijson.items(io.BytesIO(b"[1]"), "item", use_float=True)) != [1]:
            raise SystemExit("Failed the ijson reader check")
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
    from vibrational_finder.metadata import HOST_VERSION
    if (app.parent / "plugins" / f"Raman-qt-{HOST_VERSION}.zip").is_file():
        with qt_renderer():
            from vibrational_finder.ui.analysis_windows import SpectroscopyFinderWindow
if sys.argv[2] == "tkinter":
    import tkinter
    tkinter.Tcl().eval("info patchlevel")
"""


def _python(root: Path) -> Path:
    if os.name == "nt" and root.name == "env" and not (root / "Scripts/python.exe").is_file():
        return root / "python.exe"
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
            if sys.platform == "darwin" and (app_root / "toolkit/offline-runtime.json").is_file():
                requirements += extras["figure-export"] + extras["plugin-catalog"]
    elif frontend == "qt":
        requirements += extras["qt"] + extras["formats"]
    return policy(config, frontend, requirements)


def _requirements(app_root: Path, frontend: str, features: set[str] | None = None) -> list[str]:
    return _policy(app_root, frontend, features).packages


def _package_name(requirement):
    return re.sub(r"[-_.]+", "-", re.split(r"[<=>!~ ]", requirement)[0].lower())


def _split_readers(rules):
    # A trusted plugin may explicitly make one of the readers mandatory.
    optional = _READERS - rules.plugin_requirements
    readers = [r for r in rules.packages if _package_name(r) in optional]
    required = [r for r in rules.packages if r not in readers]
    return required, readers


def _probe(python: Path, requirements: list[str], frontend: str, *, python_range=None, stop=None, log_path=None) -> bool:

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


cached_checks: dict[Path, tuple[Path, RuntimePolicy]] = {}


def _environment_stamp(python, frontend, rules):
    """Cheap change detector, never an executable path or an alternative to plugin verification."""
    standalone = python.parent.name == "env"
    root = python.parent if standalone else python.parent.parent
    config = root / ("python.exe" if standalone else "pyvenv.cfg")
    if os.name != "nt" or not config.is_file() or (root / ".installing").exists():
        return None
    home = root if standalone else next((line.partition("=")[2].strip()
            for line in config.read_text(encoding="utf-8").splitlines() if line.startswith("home = ")), "")
    site = root / "Lib/site-packages"
    if not Path(home).is_absolute() or not site.is_dir():
        return None
    paths = [python, config, Path(home) / "python.exe", site, root / "sciapp-environment.json",
             Path(__file__).with_name("components.json")]
    for requirement in rules.packages:
        module = re.split(r"[<=>!~ ]", requirement)[0].replace("-", "_")
        if module.lower().startswith("pyside6"):
            module = "PySide6"
        paths.extend([site / module, site / module / "__init__.py"])
        if module.lower() == "scipy":
            paths.extend(site / name for name in ("scipy.libs", "scipy/signal", "scipy/optimize",
                                                  "scipy/linalg", "scipy/sparse", "scipy/sparse/linalg"))
        if module.lower() == "numpy":
            paths.extend(site / name for name in ("numpy.libs", "numpy/core", "numpy/_core"))
        if module.lower() == "ijson":
            paths.append(site / "ijson/backends")
    if frontend == "qt":
        paths.extend(site / "PySide6" / name for name in
                     ("QtCore.pyd", "QtWidgets.pyd", "Qt6Core.dll", "Qt6Widgets.dll", "plugins/platforms/qwindows.dll"))
        paths.append(site / "shiboken6")
    signature = sha256(_PROBE.encode())
    signature.update(runtime_profile(frontend, rules).encode())
    for path in paths:
        try:
            stat = path.stat()
            stamp = (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        except FileNotFoundError:
            stamp = None
        signature.update(repr((str(path), stamp)).encode())
    return signature.hexdigest()


def _checked_candidate(python, frontend, rules, stop, log_path, reuse):
    cached_checks.pop(python, None)
    if stop is not None and stop.is_set():
        raise InterruptedError("Setup cancelled")
    stamp = None
    if reuse and os.name == "nt":
        path = app_cache_dir(create=False) / "runtime" / (runtime_profile(frontend, rules) + ".txt")
        try:
            stamp = _environment_stamp(python, frontend, rules)
            if stamp and path.stat().st_size == 64 and path.read_text(encoding="ascii") == stamp:
                cached_checks[python] = (path, rules)
                return True
        except (OSError, ValueError):
            pass
    if not _probe(python, rules.packages, frontend, python_range=rules.python, stop=stop, log_path=log_path):
        return False
    if stamp:
        from vibrational_finder.component_store import atomic
        try:
            if stamp == _environment_stamp(python, frontend, rules):
                atomic(path, stamp.encode("ascii"))
        except (OSError, ValueError):
            pass
    return True


def _find_ready(sci_root: Path, frontend: str, rules: RuntimePolicy, *,
                stop=None, log_path=None, reuse=False, profile=None) -> Path | None:
    current = profile or runtime_profile(frontend, rules)
    tried = set()
    for python in runtime_choices(sci_root, current):
        tried.add(python)
        if _checked_candidate(python, frontend, rules, stop, log_path, reuse):
            return python
    if sys.platform == "win32" and frontend != "core":
        # A wider package range changes the Manager profile hash. Recheck
        # the previous binding against today's rules before creating anything.
        from vibrational_finder.apps.frontend_startup import read_desktop_options
        previous = read_desktop_options("requirements")
        if previous:
            old = runtime_profile(frontend, replace(rules, packages=sorted(previous)))
            if old != current:
                for python in runtime_choices(sci_root, old):
                    if python not in tried and _checked_candidate(python, frontend, rules, stop, log_path, reuse):
                        return python
    return None


def find_ready_runtime(app_root: Path, sci_root: Path, frontend: str, *, features=None, log_path=None,
                       allow_optional_missing=False, restore_readers=False) -> Path | None:
    rules = _policy(app_root, frontend, features)
    ready = _find_ready(sci_root, frontend, rules, log_path=log_path, reuse=allow_optional_missing)
    if ready or not allow_optional_missing:
        return ready
    # On a normal launch, try all complete environments first. Preserve the
    # user's saved components so the next run can use restored readers again.
    required, readers = _split_readers(rules)
    if frontend == "qt" and sys.platform != "win32":
        # On Windows both Match and index building require pybaselines.
        if "pybaselines" not in rules.plugin_requirements:
            required = [r for r in required if _package_name(r) != "pybaselines"]
    if required == rules.packages:
        return None
    ready = _find_ready(sci_root, frontend, replace(rules, packages=required),
                        profile=runtime_profile(frontend, rules), log_path=log_path)
    if ready and log_path:
        # A previous Light/older Full install may have deferred readers. Retry
        # from a newly installed Full bundle without making launch require a network.
        if (restore_readers and sys.platform == "win32" and readers and ready == shared_python(sci_root)
                and (app_root / "toolkit/offline-runtime.json").is_file()):
            try:
                with _setup_lock(log_path.parent):
                    installed = environment_info(ready)
                    wheels = packaged_wheels(app_root, installed.get("python", ""), verify=True)
                    if wheels:
                        for reader in readers:
                            if _package_name(reader) not in installed:
                                try:
                                    _install_missing(ready, [reader], app_root=app_root, sci_root=sci_root,
                                                     log_path=log_path, wheelhouse=wheels, report=lambda _: None, stop=None)
                                except (PackageSetupError, PackageConflictError):
                                    continue
                        _repair_incomplete(ready, readers, wheels, sci_root, log_path)
                        if _checked_candidate(ready, frontend, rules, None, log_path, True):
                            return ready
            except (OSError, ValueError, subprocess.CalledProcessError) as exc:
                with log_path.open("a", encoding="utf-8") as log:
                    print(f"Optional reader recovery skipped: {exc}", file=log)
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


class PackageNetworkError(ValueError):
    """Keep pip diagnostics in the setup log, with a short message in the wizard."""


class PackageConflictError(ValueError):
    """A pip plan would replace a library used by other Sci applications."""


class PackageSetupError(ValueError):
    def __init__(self, log_path, package="", *, resolving=False):
        self.log_path = log_path
        self.package = package
        self.resolving = resolving
        reason = f"No compatible package found for {package}." if package else "Package installation failed."
        super().__init__(f"{reason} See {log_path}")


class SharedPythonError(ValueError):
    """The Sci interpreter is distinct from the one running the setup wizard."""

    def __init__(self, version: str, required: str, log_path: Path):
        self.version = version
        self.required = required
        self.log_path = log_path
        self.incompatible = bool(version) and not satisfies(version, required)
        if self.incompatible:
            reason = f"Sci/env has Python {version}. This selection requires Python {required}."
        elif version:
            reason = f"Python {version} in Sci/env failed the startup check."
        else:
            reason = "Could not check Python in Sci/env."
        super().__init__(f"{reason} The shared environment is unchanged. See {log_path}")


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
            reader.seek(max(offset, reader.seek(0, os.SEEK_END) - 16384))
            tail = reader.read()
            if "--index-url" in command:
                # Only classify this pip attempt. A later dependency conflict
                # must not be reported as a network error from an earlier run.
                if any(marker in tail for marker in (
                    b"Could not fetch URL https://pypi.org/", b"SSLError(", b"ProxyError(",
                    b"NewConnectionError(", b"ConnectTimeoutError(", b"ReadTimeoutError(",
                )):
                    raise PackageNetworkError("Could not download packages from PyPI. Check your connection and try again.")
            if command[1:4] == ["-m", "pip", "install"]:
                missing = re.search(rb"No matching distribution found for ([a-zA-Z0-9._!<>=~,+-]{1,100})", tail)
                raise PackageSetupError(log_path, missing[1].decode("ascii") if missing else "",
                                        resolving="--dry-run" in command)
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
    root = sci_root / "env"
    if root.exists() or root.is_symlink():
        raise ValueError("Sci/env is unavailable or incompatible. Check the shared environment in Sci Manager.")
    base = compatible_seed(seed, sci_root, rules)
    if not satisfies(environment_info(base).get("python", ""), rules.python):
        raise ValueError("Could not determine the base Python version for the shared Sci environment.")
    root.mkdir()
    marker = root / ".installing"
    marker.touch()
    try:
        if (os.name == "nt" and base == Path(sys.executable)
                and base == Path(os.environ.get("RAMAN_STAGED_PYTHON", ""))):
            # A venv based on the temporary installer directory would break on cleanup.
            shutil.copytree(base.parent, root, dirs_exist_ok=True)
        else:
            _run([str(base), "-m", "venv", str(root)], log_path, stop=stop)
    except BaseException:
        _discard_new_env(root, sci_root)
        raise
    return root


def _discard_new_env(root: Path, sci_root: Path) -> None:
    if (root.resolve().parent == sci_root.resolve() and not root.is_symlink()
            and (root / ".installing").is_file()):
        shutil.rmtree(root)


def packaged_wheels(app_root: Path, python_version: str, *, verify=False) -> Path | None:
    """Match the installation target, not a possibly different launcher interpreter."""
    manifest = app_root / "toolkit/offline-runtime.json"
    if not manifest.is_file():
        return None
    if sys.platform == "win32" and python_version.startswith("3.11."):
        folder = manifest.parent / "offline-cp311"
    elif sys.platform == "darwin" and python_version.startswith("3.12."):
        import platform
        if platform.machine() != "arm64" or int(platform.mac_ver()[0].split(".")[0]) < 14:
            return None
        folder = manifest.parent / "offline-macos-arm64"
    else:
        return None
    if verify:
        from hashlib import file_digest
        files = json.loads(manifest.read_text(encoding="utf-8"))["wheels"]
        if not files or folder.is_symlink() or set(files) != {f.name for f in folder.glob("*.whl")}:
            raise ValueError("Incomplete offline package set. Run the full installer again.")
        for name, digest in files.items():
            path = folder / name
            with path.open("rb") as stream:
                if path.is_symlink() or file_digest(stream, "sha256").hexdigest() != digest:
                    raise ValueError(f"Damaged offline package: {name}")
    return folder if folder.is_dir() else None


def _pip_options(app_root: Path, sci_root: Path, wheelhouse: Path | None):
    offline = os.environ.get("IR_RAMAN_OFFLINE", "").strip().casefold() in {"1", "true", "yes", "on"}
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("PIP_", "PYTHON"))}
    if sys.platform == "darwin":
        env["PIP_REQUIRE_VIRTUALENV"] = "1"
        env["PIP_CACHE_DIR"] = str(app_cache_dir(create=False) / "pip")
    env["PIP_CONFIG_FILE"] = os.devnull
    if os.name == "nt":
        env["PIP_NO_CACHE_DIR"] = "1"
    args = ["--no-input", "--disable-pip-version-check", "--timeout", "60", "--retries", "3", "--only-binary=:all:"]
    bundled_wheels = app_root / "Vibrational_Finder" / "vibrational_finder" / "resources"
    if wheelhouse and not wheelhouse.is_dir():
        raise ValueError(f"Local wheelhouse not found: {wheelhouse}")
    directories = (wheelhouse, bundled_wheels)
    if wheelhouse not in (app_root / "toolkit/offline-cp311", app_root / "toolkit/offline-macos-arm64"):
        directories += (sci_root / "wheels", sci_root / "env" / "wheels")
    for directory in directories:
        if directory is not None and directory.is_dir():
            args += ["--find-links", str(directory.resolve())]
    if offline or wheelhouse:
        args.append("--no-index")
    else:
        args += ["--index-url", "https://pypi.org/simple"]
    return args, env


def _install_missing(python: Path, packages: list[str], *, app_root: Path, sci_root: Path, log_path: Path,
                     wheelhouse: Path | None, report, stop, use_index=False) -> None:
    installed = environment_info(python)
    if "python" not in installed:
        raise ValueError("Could not read the shared Sci environment.")
    if wheelhouse is None:
        wheelhouse = packaged_wheels(app_root, installed["python"], verify=True)
    options, env = _pip_options(app_root, sci_root, wheelhouse)
    if use_index and "--no-index" in options:
        from vibrational_finder.apps.distribution import offline
        if not offline():
            options.remove("--no-index")
            options += ["--index-url", "https://pypi.org/simple"]
    if sys.platform == "darwin" and "--no-index" not in options and any(
            re.split(r"[<=>!~ ]", req)[0].lower() == "ramanchada2" for req in packages):
        # The Bruker reader is pure Python, distributed on PyPI only as source.
        options.append("--no-binary=brukeropusreader")
    args = [str(python), "-m", "pip", "install", *options]
    report("install" if "--no-index" in options else "pip")
    with TemporaryDirectory(dir=log_path.parent) as stage:
        plan = Path(stage) / "plan.json"
        # Give the resolver a chance to pick an earlier compatible release.
        # The final plan check also covers unparseable/local distribution names.
        constraints = Path(stage) / "installed.txt"
        pins = [f"{name}=={version}" for name, version in installed.items()
                if name not in ("python", "platform") and re.fullmatch(r"[a-z0-9][a-z0-9-]*", name)
                and re.fullmatch(r"[0-9]+(?:\.[0-9]+)*(?:(?:a|b|rc|\.post|\.dev)[0-9]+)?", version)]
        constraints.write_text("\n".join(pins), encoding="ascii")
        _run([*args, "--dry-run", "--report", str(plan), "--constraint", str(constraints), "--", *packages],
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
            raise PackageConflictError("The requested packages conflict with the shared Sci environment: "
                                       + ", ".join(conflicts))
        if not missing:
            return
        _run([*args, "--no-deps", "--no-compile", "--", *missing],
             log_path, env=env, stop=stop, report=report)


def _repair_incomplete(python, packages, wheels, sci_root, log_path, stop=None):
    """Repair missing files only from a verified Full wheel of the installed version."""
    from importlib.metadata import distributions

    if not wheels or python != shared_python(sci_root):
        return False
    names = {_package_name(r) for r in packages} & {"numpy", "scipy", "pybaselines", "ijson"}
    site = sci_root / "env/Lib/site-packages"
    repaired = False
    for dist in distributions(path=[str(site)]):
        name = (dist.metadata.get("Name") or "").lower()
        if name not in names or not dist.version:
            continue
        wheel = next((w for w in wheels.glob("*.whl") if w.name.startswith(f"{name}-{dist.version}-")), None)
        if not wheel:
            continue
        # A version left in dist-info makes pip consider an interrupted install
        # complete. Do not change versions or reinstall on an import timeout.
        def damaged(entry):
            if (not entry.parts or entry.parts[0] not in {name, name + ".libs"} or ".." in entry.parts
                    or "tests" in entry.parts or entry.suffix not in {".py", ".pyd", ".dll"}):
                return False
            path = site / entry
            return not path.is_file() or (entry.size is not None and path.stat().st_size != entry.size)

        if not any(damaged(entry) for entry in dist.files or ()):
            continue
        if _probe(python, [name], "core", stop=stop, log_path=log_path):
            continue
        _, env = _pip_options(wheels.parent.parent, sci_root, wheels)
        _run([str(python), "-m", "pip", "install", "--no-input", "--disable-pip-version-check",
              "--no-index", "--no-deps", "--no-compile", "--force-reinstall", str(wheel)],
             log_path, env=env, stop=stop)
        repaired = True
    return repaired


def _prepare_packages(python, rules, frontend, *, app_root, sci_root, wheelhouse, log_path, report, stop):
    """Keep the one-pass setup when possible. Isolate optional readers on failure."""
    from vibrational_finder.apps.distribution import offline

    required, readers = _split_readers(rules) if sys.platform == "win32" else (rules.packages, [])
    failures = (PackageSetupError, PackageNetworkError, PackageConflictError)
    network_failed = False

    def works(packages, mode=frontend, *, repair=False):
        if _probe(python, packages, mode, python_range=rules.python, stop=stop, log_path=log_path):
            return True
        if (repair and sys.platform == "win32" and wheelhouse is None
                and (app_root / "toolkit/offline-runtime.json").is_file()):
            wheels = packaged_wheels(app_root, environment_info(python).get("python", ""), verify=True)
            if _repair_incomplete(python, packages, wheels, sci_root, log_path, stop):
                return works(packages, mode)
        return False

    def install(packages, *, retry_index=True):
        nonlocal network_failed
        params = dict(app_root=app_root, sci_root=sci_root, log_path=log_path,
                      wheelhouse=wheelhouse, report=report, stop=stop)
        try:
            try:
                _install_missing(python, packages, **params)
            except PackageSetupError as exc:
                # Only a failed local resolution can benefit from another source.
                # Never go online for an explicit wheelhouse or in offline mode.
                if (not retry_index or not exc.resolving or network_failed or offline()
                        or wheelhouse is not None or sys.platform != "win32"
                        or not (app_root / "toolkit/offline-runtime.json").is_file()
                        or not environment_info(python).get("python", "").startswith("3.11.")):
                    raise
                _install_missing(python, packages, **params, use_index=True)
        except PackageNetworkError:
            network_failed = True
            raise

    try:
        install(rules.packages, retry_index=not readers)
    except failures:
        if not readers:
            raise
    else:
        report("verify")
        if works(rules.packages, repair=True):
            return

    if not readers:
        raise ValueError("The shared Sci environment failed its dependency check.")
    if not works(required):
        install(required)
        if not works(required, repair=True):
            raise ValueError("The shared Sci environment failed its dependency check.")

    # Never substitute a different version of an installed package or skip
    # dependencies explicitly required by enabled plugins.
    deferred = []
    for requirement in readers:
        if works([requirement], "core"):
            continue
        if not network_failed or (app_root / "toolkit/offline-runtime.json").is_file():
            try:
                install([requirement])
            except failures:
                pass
            else:
                if works([requirement], "core"):
                    continue
        deferred.append(_package_name(requirement))
    report("verify")
    if not works(required):
        raise ValueError("The shared Sci environment failed its dependency check.")
    if deferred:
        with log_path.open("a", encoding="utf-8") as log:
            print("Continuing without optional readers: " + ", ".join(deferred), file=log)
        report(("deferred", ", ".join(deferred)))


def prepare_runtime(
    seed: Path, *, app_root: Path, sci_root: Path, frontend: str,
    log_path: Path, wheelhouse: Path | None = None,
    features: set[str] | None = None, report=lambda step: None, stop=None, interactive: bool = False,
) -> Path:
    """Reuse a complete Sci environment or install only its missing packages."""
    rules = _policy(app_root, frontend, features)
    if frontend == "tkinter" and features is None and not rules.plugins:
        rules = replace(rules, packages=[])
    ready = _find_ready(sci_root, frontend, rules, stop=stop, log_path=log_path,
                        reuse=not interactive and frontend != "core")
    if ready:
        return ready
    log_path.parent.mkdir(parents=True, exist_ok=True)
    required, readers = _split_readers(rules)
    if sys.platform == "win32" and readers and not shared_python(sci_root):
        # Manager environments are read-only. Reuse an existing desktop there
        # even if it lacks an optional reader, without creating a second env.
        managed = _find_ready(sci_root, frontend, replace(rules, packages=required),
                              stop=stop, log_path=log_path, profile=runtime_profile(frontend, rules))
        if managed:
            missing = [_package_name(req) for req in readers
                       if not _probe(managed, [req], "core", python_range=rules.python, stop=stop)]
            if missing:
                report(("deferred", ", ".join(missing)))
            return managed
    # A stale venv can point at an uninstalled Python while the wizard itself
    # has working Tk. Keep a clean first install on the normal Sci/env path.
    shared = sci_root / "env"
    existing_windows_env = (sys.platform == "win32" and shared.is_dir()
                            and not shared.is_symlink() and not (shared / ".installing").exists())
    if (existing_windows_env and frontend == "tkinter" and not rules.packages
            and _probe(seed, [], frontend, python_range=rules.python, stop=stop, log_path=log_path)):
        with log_path.open("a", encoding="utf-8") as log:
            print(f"Sci/env unavailable for Tk. Using checked Tk interpreter {seed} without changing Sci/env.", file=log)
        return seed
    sci_root.mkdir(parents=True, exist_ok=True)
    try:
        with _setup_lock(log_path.parent):
            created = None
            try:
                python = shared_python(sci_root)
                if python is None:
                    if existing_windows_env:
                        raise SharedPythonError("", rules.python, log_path)
                    created = _create_shared_env(seed, sci_root, rules, log_path, stop)
                    python = _python(created)
                if not _probe(python, rules.packages, frontend, python_range=rules.python,
                              stop=stop, log_path=log_path):
                    if not rules.packages or not _probe(python, [], "tkinter" if frontend == "tkinter" else "core",
                                                         python_range=rules.python, stop=stop, log_path=log_path):
                        raise SharedPythonError(environment_info(python).get("python", ""), rules.python, log_path)
                    _prepare_packages(python, rules, frontend, app_root=app_root, sci_root=sci_root,
                                      log_path=log_path, wheelhouse=wheelhouse, report=report, stop=stop)
                if created is not None:
                    (created / ".installing").unlink()
                return python
            finally:
                if created is not None:
                    _discard_new_env(created, sci_root)
    except (PackageNetworkError, PackageSetupError, PackageConflictError, SharedPythonError):
        raise
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise ValueError(f"Could not prepare the shared Sci environment: {exc}. See {log_path}.") from exc
