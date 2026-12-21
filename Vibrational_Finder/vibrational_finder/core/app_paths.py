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
    return (raman_profile_root(sci) if os.name == "nt" else sci) / "logs"


def macos_data_root() -> Path:
    sci = sci_runtime_root()
    raman = raman_profile_root(sci) / "data"
    legacy = sci / "apps" / "ir_raman_analysis_toolkit" / "data"
    # Keep both profiles intact. The standalone app's profile takes precedence.
    return legacy if not raman.is_dir() and legacy.is_dir() else raman


def app_data_root() -> Path:
    configured = os.environ.get("IR_RAMAN_DATA_DIR")
    if configured:
        return Path(configured)
    if os.name == "nt":
        return raman_profile_root(sci_runtime_root()) / "data"
    if sys.platform == "darwin":
        return macos_data_root()
    return sci_runtime_root() / "apps" / "ir_raman_analysis_toolkit" / "data"
