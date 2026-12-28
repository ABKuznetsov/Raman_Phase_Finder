"""Choose, prepare and launch Raman from any native entry point."""

import argparse
from http.client import HTTPException
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
SOURCES = str(ROOT / "Vibrational_Finder")
sys.path.insert(0, SOURCES)

from setup_runtime import find_ready_runtime, prepare_runtime
from vibrational_finder.apps.frontend_startup import (
    FRONTEND_ENV, available_frontends, choose_frontend, frontend_label, is_qt_package,
    read_frontend_preference, read_worker_limit, write_frontend_preference,
)
from vibrational_finder.core.app_paths import app_data_root, app_log_dir, sci_runtime_root, migrate_profile
from vibrational_finder.macos_runtime import native_python_command, runtime_is_usable

_GUI = "vibrational_finder.apps.finder_gui_release"
_CLI = "vibrational_finder.apps.raman_cli"
_BUILTIN = {"core", "tkinter", "qt"}
_MAC_SETUP_ERROR = """
on run argv
    display dialog (item 1 of argv) with title "Raman Phase Finder" buttons {"OK"} default button "OK" with icon stop
end run
"""


def _tk_seed(sci: Path) -> Path | None:
    from runtime_candidates import discovered_pythons, managed_pythons, shared_python

    candidates = (
        shared_python(sci), sys.executable, *managed_pythons(sci), *discovered_pythons(),
        "/Library/Frameworks/Python.framework/Versions/3.15/bin/python3",
        "/Library/Frameworks/Python.framework/Versions/3.14/bin/python3",
        "/Library/Frameworks/Python.framework/Versions/3.13/bin/python3",
        "/Library/Frameworks/Python.framework/Versions/3.12/bin/python3",
        "/Library/Frameworks/Python.framework/Versions/3.11/bin/python3",
        shutil.which("python3"),
    )
    check = str(ROOT / "toolkit" / "seed_probe.py")
    for python in dict.fromkeys(Path(path) for path in candidates if path):
        if runtime_is_usable(python, probe=("-IB", check, "--tk-only")):
            return python
    return None


def _show_setup_error(frontend: str, log_path: Path) -> None:
    if sys.platform != "darwin" or (sys.stdin and sys.stdout and sys.stdin.isatty() and sys.stdout.isatty()):
        return
    label = "Tkinter" if frontend == "tkinter" else "Qt"
    message = (f"Could not prepare the {label} interface. Relaunch Raman Phase Finder to try again."
               f"\n\nSetup log:\n{log_path}")
    try:
        subprocess.run(["/usr/bin/osascript", "-e", _MAC_SETUP_ERROR, message], check=False,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def _environment(sci: Path, frontend: str) -> dict[str, str]:
    env = os.environ.copy()
    env.pop("RAMAN_DISCOVERED_PYTHONS", None)
    env.pop("RAMAN_STAGED_PYTHON", None)
    data = app_data_root()
    env.update(IR_RAMAN_SCI_ROOT=str(sci), IR_RAMAN_DATA_DIR=str(data), PYTHONDONTWRITEBYTECODE="1")
    env["IR_RAMAN_LOG_DIR"] = str(app_log_dir(sci))
    from vibrational_finder.core.cache import app_cache_dir
    env.setdefault("IR_RAMAN_PHASE_FINDER_CACHE_DIR", str(app_cache_dir(create=False)))
    env.setdefault("NUMBA_CACHE_DIR", str(Path(env["IR_RAMAN_PHASE_FINDER_CACHE_DIR"]) / "numba"))
    config = Path(env["IR_RAMAN_PHASE_FINDER_CACHE_DIR"]) if sys.platform == "darwin" else data.parent
    env.setdefault("MPLCONFIGDIR", str(config / "matplotlib"))
    env.setdefault("IR_RAMAN_CHECK_UPDATES", "1")
    if limit := read_worker_limit():
        env.setdefault("RAMAN_MAX_WORKERS", str(limit))
    # Finder schedules numerical work through Core. Avoid an additional pool
    # per solver, while retaining explicit library settings from the user.
    for key in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS",
                "NUMEXPR_NUM_THREADS"):
        env.setdefault(key, "1")
    env["PYTHONPATH"] = SOURCES + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    if (ROOT / "toolkit/components.json").is_file():
        from vibrational_finder.component_store import configure_launch
        configure_launch(env)
    if frontend == "qt":
        env["PYQTGRAPH_QT_LIB"] = "PySide6"
        env.setdefault("QT_OPENGL", "software")
        env.setdefault("QT_QUICK_BACKEND", "software")
        if os.name == "nt":
            env.setdefault("QT_ANGLE_PLATFORM", "warp")
    return env


def _launch_runtime(python: Path, arguments: list[str], env: dict[str, str]) -> int:
    command = native_python_command(python, "-BP", *arguments)
    if os.name == "nt":
        return subprocess.call(command, env=env)
    os.execve(command[0], command, env)
    raise AssertionError("exec returned without launching the runtime")


def _install_mac_panel():
    # Keep user approvals, removals and independently updated versions intact.
    from vibrational_finder.plugins.package_store import PluginStore, PUBLICATION_RELEASE
    store = PluginStore(app_data_root() / "plugins")
    records = json.loads((ROOT / "toolkit/components.json").read_bytes())
    for key, plugin_id in (("publication", PUBLICATION_RELEASE.plugin_id),
                           ("deconvolution", "raman-deconvolution")):
        record = records.get(key)
        if not record or plugin_id in store._saved_state():
            continue
        version = record["version"]
        if key == "publication" and version != PUBLICATION_RELEASE.version:
            continue
        archive = ROOT.parent / "plugins" / f"Raman-{key.title()}-{version}.zip"
        try:
            entry = store.install(archive, expected_sha256=record["sha256"])
            store.set_enabled(entry.id, False)
        except (OSError, ValueError, KeyError) as exc:
            print(f"{plugin_id}: {exc}", file=sys.stderr)


def _runtime_wheelhouse(frontend: str) -> Path | None:
    override = os.environ.get("RAMAN_RUNTIME_WHEELHOUSE")
    if override:
        return Path(override)
    if frontend == "qt":
        py_tag = f"cp{sys.version_info.major}{sys.version_info.minor}"
        bundled = ROOT / "runtime-wheels" / f"{platform.machine()}-{py_tag}"
        if bundled.is_dir():
            return bundled
    return None


def _desktop_setup(options, sci, log, tk_seed, choices):
    import desktop_setup
    from vibrational_finder.apps.distribution import component
    from setup_runtime import _requirements
    from vibrational_finder.apps.frontend_startup import desktop_setup_confirmed, read_desktop_options

    previous = read_desktop_options()
    forced = None if options.choose_frontend else options.frontend or os.environ.get(FRONTEND_ENV)
    legacy = read_frontend_preference(include_package=True) if previous is None and not forced else None
    interactive = options.choose_frontend or (not forced and not desktop_setup_confirmed())
    selected = desktop_setup.selection(previous or ({"qt"} if legacy == "qt" else set()))
    if forced:
        if forced not in choices:
            raise ValueError(f"Unknown or unavailable frontend {forced!r}.")
        if forced == "qt":
            selected = desktop_setup.selection(selected | {"qt"})
        else:
            selected -= {"qt", "scipy", "numpy", "formats"}
    error = ""
    verified = None
    if not interactive:
        frontend = forced or ("qt" if "qt" in selected else "tkinter")
        try:
            requested = _requirements(ROOT, frontend, selected)
            if requested:
                verified = find_ready_runtime(
                    ROOT, sci, frontend, features=selected, log_path=log,
                    restore_readers=not forced and "formats" in selected and not _runtime_wheelhouse(frontend),
                    allow_optional_missing=not getattr(options, "setup_only", False))
                # On Windows the saved selection already authorizes setup.
                # Try to complete it first, then offer the chooser on failure.
                if not verified and not forced and tk_seed and sys.platform != "win32":
                    interactive = True
                    if frontend == "qt":
                        error = desktop_setup.QT_SETUP_NEEDED
                    else:
                        error = ("Не найдена совместимая среда. " if desktop_setup.system_language() == "ru"
                                 else "No compatible environment found. ") + ", ".join(requested)
        except ValueError as exc:
            if forced or not tk_seed:
                raise
            interactive, error = True, str(exc)
    def prepare(selected, report=lambda step: None, stop=None):
        selected = set(selected)
        if options.language:
            selected.discard("ru")
            if options.language == "ru":
                selected.add("ru")
        frontend = forced or ("qt" if "qt" in selected else "tkinter")
        if frontend not in choices:
            raise ValueError(f"Unavailable desktop: {frontend}")
        for key in ("ru", "qt"):
            if key in selected:
                report(key)
                component(ROOT, sci, key, stop=stop)
        seed = tk_seed if frontend == "tkinter" else Path(sys.executable)
        if verified is not None and not interactive:
            return frontend, verified, selected
        report("check")
        python = prepare_runtime(seed, app_root=ROOT, sci_root=sci, frontend=frontend, log_path=log,
                                 wheelhouse=_runtime_wheelhouse(frontend), features=selected,
                                 report=report, stop=stop, interactive=interactive)
        return frontend, python, selected

    if not interactive:
        try:
            frontend, python, selected = prepare(selected)
        except (ValueError, OSError, HTTPException) as exc:
            if forced or options.language or not tk_seed:
                raise
            error = exc
            interactive = True
    if interactive:
        ready = desktop_setup.choose(ROOT, sci, selected, error, prepare,
                                     first_run=previous is None and not legacy)
        if ready is None:
            return None
        (frontend, python, selected), worker_limit = ready
        write_frontend_preference(frontend, available=choices, components=selected, setup_confirmed=True,
                                  worker_limit=worker_limit,
                                  requirements=_requirements(ROOT, frontend, selected))
    language = "ru" if "ru" in selected else "en"
    if sys.platform == "darwin" and not forced and not getattr(options, "resolve_launch", None):
        from mac_cleanup import finish
        finish(ROOT, sci, python, log, language, {"qt", "formats"} <= selected,
               not getattr(options, "setup_only", False))
    return frontend, python, language


def main(argv: list[str] | None = None, *, retry=True) -> int:
    parser = argparse.ArgumentParser(description=__doc__, add_help=False, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--frontend", help="Run the chosen frontend without a chooser")
    mode.add_argument("--choose-frontend", "--configure", action="store_true", help="Configure the desktop and downloads")
    parser.add_argument("--language", choices=("en", "ru"), help="Use this language for one desktop launch")
    mode.add_argument("--set-frontend", help="Save a frontend choice without installing it")
    mode.add_argument("--list-frontends", action="store_true", help="List desktop choices without installing them")
    mode.add_argument("--core-only", action="store_true", help="Run the CLI without any GUI toolkit")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--check-updates", action="store_true", help="Check for a compatible stable release")
    action.add_argument("--update", action="store_true", help="Update the Raman shell or upgrade a legacy installation")
    action.add_argument("--setup-only", action="store_true", help="Prepare the runtime without launching Raman")
    action.add_argument("--resolve-launch", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--preview-files", type=Path, help=argparse.SUPPRESS)
    args = list(sys.argv[1:] if argv is None else argv)
    separator = args.index("--") if "--" in args else len(args)
    options, arguments = parser.parse_known_args(args[:separator])
    if any(flag in arguments for flag in ("-h", "--help")):
        parser.print_help()
        return 0
    if separator < len(args):
        arguments += args[separator + int(options.core_only):]
    sci = sci_runtime_root()
    migrate_profile(sci)
    from vibrational_finder.core.app_paths import configure_runtime_paths
    configure_runtime_paths()
    log = app_log_dir(sci) / "ir_raman_setup.log"
    python = None
    saved = None
    remember = False
    preparing = False
    qt_package = is_qt_package()
    from vibrational_finder.apps.frontend_startup import read_desktop_options
    language = options.language or ("ru" if "ru" in (read_desktop_options() or ()) else "en")
    try:
        if options.preview_files:
            if not options.resolve_launch or arguments:
                raise ValueError("Preview paths require --resolve-launch without positional arguments.")
            files = json.loads(options.preview_files.read_text(encoding="utf-8-sig"))
            if not isinstance(files, list) or not all(isinstance(item, str) for item in files):
                raise ValueError("Invalid preview document list")
            arguments = ["--", *files]
        if options.check_updates or options.update:
            from updater import update
            return update(sci, install=options.update)
        def current_runtime(name):
            return find_ready_runtime(ROOT, sci, name, log_path=log,
                                      allow_optional_missing=not options.setup_only)

        if options.core_only:
            frontend, seed = "core", Path(sys.executable)
            # The Windows seed is already verified. These two read-only reports
            # use the bundled Core and need no scientific packages in Sci/env.
            if (sys.platform == "win32" and not options.setup_only and not options.resolve_launch
                    and arguments and arguments[0] in {"permissions", "sdk"}):
                python = seed
        else:
            tk_seed = _tk_seed(sci)
            choices = ("qt", *(("tkinter",) if tk_seed else ()),
                       *(name for name in available_frontends() if name not in _BUILTIN))
            if options.list_frontends:
                for name in choices:
                    print(f"{name}\t{frontend_label(name)}")
                return 0
            if options.set_frontend is not None:
                if (ROOT / "toolkit/components.json").is_file() and options.set_frontend in {"qt", "tkinter"}:
                    from desktop_setup import selection
                    from setup_runtime import _requirements
                    components = read_desktop_options() or set()
                    components.discard("qt")
                    if options.set_frontend == "qt":
                        components.add("qt")
                    components = selection(components)
                    write_frontend_preference(options.set_frontend, available=choices, components=components, setup_confirmed=True,
                        requirements=_requirements(ROOT, options.set_frontend, components))
                else:
                    write_frontend_preference(options.set_frontend, available=choices)
                return 0
            frontend = options.frontend or (None if options.choose_frontend else os.environ.get(FRONTEND_ENV))
            minimal = (ROOT / "toolkit/components.json").is_file()
            if minimal and not frontend and not options.choose_frontend:
                saved = read_frontend_preference()
                if saved in choices and saved not in _BUILTIN:
                    frontend = saved
            if minimal and (not frontend or frontend in {"tkinter", "qt"}):
                result = _desktop_setup(options, sci, log, tk_seed, choices)
                if result is None:
                    return 0
                frontend, python, language = result
            elif not frontend and not options.choose_frontend:
                saved = read_frontend_preference()
                if qt_package and saved is None:
                    frontend = "qt"
                    remember = True
                elif saved and saved in choices:
                    python = current_runtime(saved if saved in _BUILTIN else "core")
                    if python is not None or saved == "tkinter" or (qt_package and saved == "qt"):
                        frontend = saved
                    else:
                        choices = (saved, *(name for name in choices if name != saved))
            if not frontend:
                shown, frontend = choose_frontend(choices)
                if not shown:
                    if not options.choose_frontend and saved is None:
                        python = current_runtime("qt")
                        if python is not None:
                            frontend = "qt"
                    if frontend is None and not options.choose_frontend and tk_seed:
                        frontend = "tkinter"
                    if frontend is None:
                        raise ValueError("No chooser is available. Use --frontend NAME or --core-only.")
                elif frontend is None:
                    return 0
                else:
                    remember = True
            if frontend not in choices:
                raise ValueError(f"Unknown or unavailable frontend {frontend!r}. Use --list-frontends.")
            seed = tk_seed if frontend == "tkinter" else Path(sys.executable)

        if python is None and frontend == "qt" and not options.setup_only and not minimal:
            python = current_runtime(frontend)
        if python is None:
            preparing = True
            python = prepare_runtime(seed, app_root=ROOT, sci_root=sci,
                                     frontend=frontend if frontend in _BUILTIN else "core", log_path=log,
                                     wheelhouse=_runtime_wheelhouse(frontend))
            preparing = False
        if remember:
            write_frontend_preference(frontend, available=choices)
        if sys.platform == "darwin" and not options.core_only and minimal:
            try:
                _install_mac_panel()
            except (OSError, ValueError, KeyError) as exc:
                print(f"Plugins: {exc}", file=sys.stderr)
        if options.setup_only:
            return 0
        command = ["-m", _CLI] if options.core_only else ["-m", _GUI, "--frontend", frontend]
        env = _environment(sci, frontend)
        env["RAMAN_UI_LANGUAGE"] = language
        if options.resolve_launch:
            # The native splash must watch the actual desktop process, not its parent.
            argv = ["-BP", *command, *arguments]
            changes = {key: value for key, value in env.items() if os.environ.get(key) != value}
            for key in ("TMP", "TEMP", "TMPDIR", "SCIENTIFIC_CORE_UARM_DIR", "NUMBA_CACHE_DIR", "MPLCONFIGDIR"):
                if key in env:
                    changes[key] = env[key]
            with options.resolve_launch.open("x", encoding="utf-8") as output:
                json.dump({"python": str(python), "arguments": argv, "command_line": subprocess.list2cmdline(argv),
                           "environment": changes}, output)
            return 0
        from setup_runtime import cached_checks, _probe
        marker = "IR_RAMAN_PHASE_FINDER_READY_FILE"
        if retry and python in cached_checks and frontend in {"qt", "tkinter"} and not env.get(marker):
            # Never replay a session after a window opened or a CLI job ran.
            with TemporaryDirectory(prefix="raman-start-", ignore_cleanup_errors=True) as temp:
                ready = Path(temp) / "ready"
                try:
                    result = _launch_runtime(python, [*command, *arguments], {**env, marker: str(ready)})
                except OSError:
                    result = 1
                if not result or ready.exists():
                    return result
            path, rules = cached_checks.pop(python)
            path.unlink(missing_ok=True)
            if _probe(python, rules.packages, frontend, python_range=rules.python, log_path=log):
                return result
            return main(argv, retry=False)
        return _launch_runtime(python, [*command, *arguments], env)
    except (OSError, ValueError, HTTPException, subprocess.CalledProcessError) as exc:
        details = "" if options.update or options.check_updates else f" (setup log: {log})"
        print(f"Raman Phase Finder: {exc}{details}", file=sys.stderr)
        if preparing and (remember or (qt_package and saved == "qt")):
            _show_setup_error(frontend, log)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
