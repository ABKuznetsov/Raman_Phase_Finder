"""Discover and select a desktop provider without importing a GUI toolkit."""

from __future__ import annotations

from collections.abc import Sequence
from importlib.metadata import EntryPoint, entry_points
from importlib.util import find_spec
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import NamedTemporaryFile

from vibrational_finder.core.app_paths import app_data_root


QT_FRONTEND = "qt"
TKINTER_FRONTEND = "tkinter"
FRONTEND_ENTRY_GROUP = "raman_phase_finder.frontend.v1"
FRONTEND_ENV = "RAMAN_FRONTEND"
QT_PACKAGE_ENV = "RAMAN_QT_PACKAGE"
_TKINTER_PACKAGE = "vibrational_finder.tkinter_preview"
_NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")
_active_frontend = QT_FRONTEND


def _entries() -> dict[str, list[EntryPoint]]:
    entries: dict[str, list[EntryPoint]] = {}
    for entry in entry_points(group=FRONTEND_ENTRY_GROUP):
        if entry.name != QT_FRONTEND and _NAME.fullmatch(entry.name):
            entries.setdefault(entry.name, []).append(entry)
    return entries


def qt_available() -> bool:
    try:
        return all(find_spec(name) is not None for name in ("PySide6", "pyqtgraph"))
    except (ImportError, ValueError):
        return False


def tkinter_available() -> bool:
    """Probe the bundled desktop on all platforms without initializing Tk."""
    try:
        return all(find_spec(name) is not None for name in ("tkinter", "_tkinter", _TKINTER_PACKAGE))
    except (ImportError, ValueError):
        return False


def available_frontends() -> tuple[str, ...]:
    entries = _entries()
    alternatives = [name for name, providers in entries.items() if len(providers) == 1]
    if TKINTER_FRONTEND not in entries and tkinter_available():
        alternatives.append(TKINTER_FRONTEND)
    return (*((QT_FRONTEND,) if qt_available() else ()), *sorted(alternatives))


def frontend_label(name: str) -> str:
    if name == QT_FRONTEND:
        return "Qt (built in)"
    if name == TKINTER_FRONTEND and tkinter_available() and name not in _entries():
        return "Tkinter (preview)"
    return name


def current_frontend() -> str:
    return _active_frontend


def set_current_frontend(name: str) -> None:
    global _active_frontend
    _active_frontend = name


def is_qt_package() -> bool:
    return os.environ.get(QT_PACKAGE_ENV) == "1"


def _frontend_preference_path() -> Path:
    name = "desktop-frontend-macos-qt.json" if is_qt_package() else "desktop-frontend.json"
    return app_data_root() / name


def read_frontend_preference(*, include_package: bool = False) -> str | None:
    path = _frontend_preference_path()
    if include_package and not path.is_file():
        path = path.with_name("desktop-frontend-macos-qt.json")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    name = value.get("frontend") if isinstance(value, dict) else None
    return name if isinstance(name, str) and _NAME.fullmatch(name) else None


def desktop_preferences() -> dict:
    try:
        data = json.loads(_frontend_preference_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise ValueError("Invalid desktop preferences.")
    return data


def read_desktop_options(key: str = "components") -> set[str] | None:
    try:
        data = json.loads(_frontend_preference_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    items = data.get(key) if isinstance(data, dict) else None
    if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
        return None
    return set(items)


def read_worker_limit() -> int:
    """Zero leaves the application ceiling to Scientific Core."""
    try:
        data = json.loads(_frontend_preference_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    limit = data.get("max_workers") if isinstance(data, dict) else None
    return limit if type(limit) is int and limit > 0 else 0


def desktop_setup_confirmed() -> bool:
    """Old installers inferred components, including [] for Tk, without a user choice."""
    try:
        data = json.loads(_frontend_preference_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict) or data.get("setup_confirmed") is not True:
        return False
    for key in ("components", "requirements"):
        if not isinstance(data.get(key), list) or not all(isinstance(item, str) for item in data[key]):
            return False
    return data.get("frontend") == ("qt" if "qt" in data["components"] else "tkinter")


def write_frontend_preference(name: str, *, available: Sequence[str] | None = None,
                              components: set[str] | None = None, requirements: list[str] | None = None,
                              setup_confirmed: bool = False, worker_limit: int | None = None) -> None:
    """Save an installed frontend or a choice supplied by setup before installation."""
    choices = available_frontends() if available is None else available
    if not _NAME.fullmatch(name) or name not in choices:
        raise ValueError(f"Frontend {name!r} is not available.")
    path = _frontend_preference_path()
    previous = read_desktop_options() if components is None else set(components)
    try:
        saved_scale = desktop_preferences().get("interface_scale")
    except (OSError, ValueError):
        saved_scale = None
    data = {"frontend": name}
    if saved_scale is not None:
        data["interface_scale"] = saved_scale
    if worker_limit is None:
        worker_limit = read_worker_limit()
    if type(worker_limit) is not int or worker_limit < 0:
        raise ValueError("Expected a nonnegative CPU limit.")
    if worker_limit:
        data["max_workers"] = worker_limit
    if previous is not None:
        previous.discard("qt")
        if name == "qt":
            previous.add("qt")
        data["components"] = sorted(previous)
        if setup_confirmed or desktop_setup_confirmed():
            data["setup_confirmed"] = True
        data["requirements"] = sorted(requirements if requirements is not None
                                      else read_desktop_options("requirements") or ())
    _write_preferences(path, data)


def write_language_preference(enabled: bool) -> None:
    """Change the language component only, not the chosen renderer or setup confirmation."""
    path = _frontend_preference_path()
    data = desktop_preferences()
    components = data.get("components", ["qt"] if data.get("frontend") == "qt" else [])
    if not isinstance(components, list) or not all(isinstance(item, str) for item in components):
        raise ValueError("Invalid desktop components.")
    data["components"] = [c for c in components if c != "ru"] + (["ru"] if enabled else [])
    _write_preferences(path, data)


def _write_preferences(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, prefix=".desktop-frontend-", delete=False) as file:
        try:
            json.dump(data, file)
            file.close()
            os.replace(file.name, path)
        finally:
            if not file.closed:
                file.close()
            Path(file.name).unlink(missing_ok=True)


def load_external_frontend(name: str):
    entries = _entries().get(name, [])
    if len(entries) > 1:
        raise ValueError(f"Multiple packages provide frontend {name!r}. Uninstall the duplicate provider.")
    if entries:
        provider = entries[0].load()
    elif name == TKINTER_FRONTEND and tkinter_available():
        from vibrational_finder.tkinter_preview.desktop import provider
    else:
        raise ValueError(f"Frontend {name!r} is not installed. Use --list-frontends to see the choices.")
    if not callable(getattr(provider, "run", None)):
        raise ValueError(f"Frontend {name!r} must export an object with run(host).")
    return provider


_MAC_CHOOSER = """
on run interfaceNames
    set picked to choose from list interfaceNames with title "Raman Phase Finder" with prompt "Choose a desktop interface. You can change it later in Settings." default items {item 1 of interfaceNames}
    if picked is false then return ""
    return item 1 of picked
end run
"""

_WINDOWS_CHOOSER = """
$ErrorActionPreference = 'Stop'
$choice = $input | Out-GridView -Title 'Raman Phase Finder — Choose a desktop interface' -OutputMode Single
if ($null -ne $choice) { [Console]::WriteLine($choice) }
"""


def choose_frontend(names: tuple[str, ...]) -> tuple[bool, str | None]:
    """Return whether a chooser was shown and the choice (None on cancel)."""
    if not names:
        return False, None
    if sys.stdin and sys.stdout and sys.stdin.isatty() and sys.stdout.isatty():
        print("Choose a desktop interface for Raman Phase Finder:")
        for name in names:
            print(f"  {name}: {frontend_label(name)}")
        try:
            while True:
                choice = input(f"Interface [{names[0]}], or q to cancel: ").strip() or names[0]
                if choice in names:
                    return True, choice
                if choice == "q":
                    break
                print("Choose an interface from the list.")
        except (EOFError, KeyboardInterrupt):
            pass
        return True, None

    labels = {frontend_label(name): name for name in names}
    if sys.platform == "darwin" and os.path.isfile("/usr/bin/osascript"):
        command = ["/usr/bin/osascript", "-e", _MAC_CHOOSER, *labels]
        cancel_code = None  # AppleScript returns an empty reply on cancel.
        stdin = None
    elif os.name == "nt":
        powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        if not powershell.is_file():
            return False, None
        command = [str(powershell), "-NoProfile", "-NonInteractive", "-Command", _WINDOWS_CHOOSER]
        cancel_code = None
        stdin = "\n".join(labels) + "\n"
    elif (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) and (zenity := shutil.which("zenity")):
        command = [zenity, "--list", "--title=Raman Phase Finder", "--text=Choose a desktop interface",
                   "--column=Desktop interface", *labels]
        cancel_code = 1
        stdin = None
    else:
        return False, None
    try:
        result = subprocess.run(command, input=stdin, capture_output=True, text=True, check=False)
    except OSError:
        return False, None
    if result.returncode == 0:
        return True, labels.get(result.stdout.strip())
    return (True, None) if result.returncode == cancel_code else (False, None)
