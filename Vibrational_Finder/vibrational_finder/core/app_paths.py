"""Paths shared by the GUI, CLI and plugin installer."""

import os
from pathlib import Path
import sys


def system_path(path: Path) -> Path:
    """Expand only the macOS /var system alias, leaving user symlinks detectable."""
    if sys.platform == "darwin" and path.is_relative_to("/var/folders") and Path("/var").resolve() == Path("/private/var"):
        return Path("/private/var") / path.relative_to("/var")
    return path


def host_root() -> Path:
    return Path(os.environ.get("RAMAN_HOST_ROOT") or Path(__file__).resolve().parents[3])


def shared_plugins_root() -> Path | None:
    """Only the installed Windows desktop has a machine-wide plugin directory."""
    if os.environ.get("RAMAN_LEARNING_DEMO") == "1":
        return None
    app = host_root()
    if os.name == "nt" and (app / "toolkit/installer.ini").is_file():
        return app.parent / "plugins"
    return None


def sci_runtime_root() -> Path:
    configured = os.environ.get("IR_RAMAN_SCI_ROOT")
    if not configured:
        configured = os.environ.get("SCI_MANAGER_ROOT")
        if configured and os.name == "nt":
            target = Path(configured)
            default = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "Sci"
            if (not target.is_absolute() or len(target.drive) != 2 or not target.name
                    or (target != default and not target.is_dir())):
                raise OSError(f"Raman storage is unavailable. Reconnect the drive or run Custom setup. {target}")
    if configured:
        return Path(configured)
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Sci"
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
        return Path(local) / "Sci"
    return Path.home() / ".local" / "share" / "Sci"


def shared_updates() -> bool:
    """Only newer native launchers know how to mount machine-wide archives."""
    if shared_plugins_root() is None:
        return False
    flags = (host_root() / "toolkit/installer.ini").read_text(encoding="utf-8-sig", errors="replace")
    return "SharedStorage=2" in flags.splitlines()


def shared_archive(kind, ident, version, digest, *, source=None):
    """Ask the installed helper to publish or retire one immutable archive."""
    import subprocess
    if not shared_updates():
        raise ValueError("This operation needs the updated Raman installer.")
    args = [kind, ident, version, digest]
    if source is None:
        args.insert(0, "--retire")
    else:
        args.append(str(source.absolute()))
    result = subprocess.run([str(host_root().parent / "RamanPluginInstall.exe"), *args], check=False)
    if result.returncode:
        raise OSError(f"Raman package operation failed ({result.returncode}).")


def raman_profile_root(sci: Path) -> Path:
    """Keep Raman's profile separate from the shared Sci interpreter."""
    return sci / "apps" / "Raman Phase Finder"


def configure_runtime_paths() -> None:
    """Contain process-local scratch files, including inherited child processes."""
    if os.name != "nt":
        return
    import tempfile
    from .cache import app_cache_dir

    cache = app_cache_dir()
    scratch = cache / "temp"
    scratch.mkdir(exist_ok=True)
    if scratch.resolve() != cache.resolve() / "temp":
        raise ValueError("Invalid Raman temporary folder.")
    for key in ("TMP", "TEMP", "TMPDIR"):
        os.environ[key] = str(scratch)
    tempfile.tempdir = str(scratch)
    os.environ.setdefault("MPLCONFIGDIR", str(cache / "matplotlib"))
    os.environ.setdefault("NUMBA_CACHE_DIR", str(cache / "numba"))
    # Older Windows bootstraps set this before loading the updated shell.
    # Discard only their generated private path. Keep custom and demo budgets.
    if (os.environ.get("RAMAN_BUNDLED_SHELL") and os.environ.get("RAMAN_HOST_ROOT")
            and os.environ.get("SCIENTIFIC_CORE_UARM_DIR") == str(cache / "uarm-v1")):
        del os.environ["SCIENTIFIC_CORE_UARM_DIR"]
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")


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
