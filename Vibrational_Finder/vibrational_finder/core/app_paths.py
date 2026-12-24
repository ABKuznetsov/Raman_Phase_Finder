"""Paths shared by the GUI, CLI and plugin installer."""

import os
from pathlib import Path
import sys


def host_root() -> Path:
    return Path(os.environ.get("RAMAN_HOST_ROOT") or Path(__file__).resolve().parents[3])


def shared_plugins_root() -> Path | None:
    """Only the installed Windows desktop has a machine-wide plugin directory."""
    app = host_root()
    if os.name == "nt" and (app / "toolkit/installer.ini").is_file():
        return app.parent / "plugins"
    return None


def sci_runtime_root() -> Path:
    configured = os.environ.get("IR_RAMAN_SCI_ROOT")
    if sys.platform == "darwin" and not configured:
        configured = os.environ.get("SCI_MANAGER_ROOT")
    if configured:
        return Path(configured)
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Sci"
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
        return Path(local) / "Sci"
    return Path.home() / ".local" / "share" / "Sci"


def raman_profile_root(sci: Path) -> Path:
    """Keep Raman's profile separate from the shared Sci interpreter."""
    return sci / "apps" / "Raman Phase Finder"


def app_log_dir(sci: Path) -> Path:
    configured = os.environ.get("IR_RAMAN_LOG_DIR")
    if configured:
        return Path(configured)
    return raman_profile_root(sci) / "logs"


def migrate_profile(sci: Path) -> None:
    """Adopt a legacy profile once. Never merge two independent data stores."""
    profile = raman_profile_root(sci)
    profile.mkdir(parents=True, exist_ok=True)
    old = sci / "apps" / "ir_raman_analysis_toolkit" / "data"
    if not os.environ.get("IR_RAMAN_DATA_DIR") and old.is_dir() and not old.is_symlink():
        data = profile / "data"
        if not data.exists():
            try:
                old.rename(data)
            except OSError:
                if not data.is_dir():
                    raise
    for source, target in ((sci / "updates" / "raman", profile / "updates"),
                           (sci / "raman-components", profile / "components" / "archives")):
        if source.is_dir() and not source.is_symlink() and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                source.rename(target)
            except OSError:
                if not target.is_dir():
                    raise


def app_data_root() -> Path:
    configured = os.environ.get("IR_RAMAN_DATA_DIR")
    if configured:
        return Path(configured)
    sci = sci_runtime_root()
    data = raman_profile_root(sci) / "data"
    if not data.is_dir() and (sci / "apps" / "ir_raman_analysis_toolkit" / "data").is_dir():
        migrate_profile(sci)
    return data


def macos_data_root() -> Path:
    return app_data_root()
