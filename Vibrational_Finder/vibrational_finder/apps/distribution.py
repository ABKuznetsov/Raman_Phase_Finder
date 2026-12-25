"""Small, standard-library-only downloads for the launcher and official desktop components."""
from __future__ import annotations

from dataclasses import dataclass
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zipfile import ZipFile
from urllib.request import Request, urlopen

from vibrational_finder.core.app_paths import host_root
from vibrational_finder.core.app_paths import raman_profile_root
from vibrational_finder.metadata import HOST_VERSION, GITHUB_URL


def offline() -> bool:
    return os.environ.get("IR_RAMAN_OFFLINE", "").strip().casefold() in {"1", "on", "yes", "true"}


def remote(url: str):
    if offline():
        raise ValueError("Offline mode: download disabled.")
    if not url.startswith("https://"):
        raise ValueError("HTTPS required.")
    response = urlopen(Request(url, headers={"User-Agent": f"Raman/{HOST_VERSION}"}), timeout=30)
    if not response.geturl().startswith("https://"):
        response.close()
        raise ValueError("Insecure download redirect.")
    return response


@dataclass(frozen=True)
class Asset:
    name: str
    sha256: str
    size_bytes: int

    def __post_init__(self):
        if not (isinstance(self.name, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.+-]{0,149}", self.name)
                and isinstance(self.sha256, str) and re.fullmatch(r"[0-9a-f]{64}", self.sha256)
                and type(self.size_bytes) is int and 0 < self.size_bytes <= 512 * 1024**2):
            raise ValueError("Invalid asset name, SHA-256 or size.")

    def valid(self, path: Path) -> bool:
        if path.is_symlink() or not path.is_file() or path.stat().st_size != self.size_bytes:
            return False
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest() == self.sha256

    def obtain(self, pool: Path, url: str, *, local: Path | None = None, stop=None) -> Path:
        # Keep older versions usable even if the transfer fails or another instance is open.
        path = pool / self.sha256 / self.name
        if self.valid(path):
            return path
        with (local.open("rb") if local else remote(url)) as source:
            path.parent.mkdir(parents=True, exist_ok=True)
            out = NamedTemporaryFile(dir=path.parent, delete=False)
            temp = Path(out.name)
            try:
                with out:
                    while chunk := source.read(64 * 1024):
                        if stop is not None and stop.is_set():
                            raise InterruptedError("Setup cancelled")
                        if out.tell() + len(chunk) > self.size_bytes:
                            raise ValueError("Download larger than declared size.")
                        out.write(chunk)
                if not self.valid(temp):
                    raise ValueError(f"{self.name}: SHA-256 or size mismatch.")
                temp.replace(path)
            finally:
                temp.unlink(missing_ok=True)
        return path


def component(root: Path, sci: Path, key: str, *, acquire: bool = True, stop=None) -> Path:
    manifest = json.loads((root / "toolkit/components.json").read_text(encoding="utf-8"))
    try:
        asset = Asset(**manifest[key])
    except (KeyError, TypeError) as exc:
        raise ValueError(f"Unknown desktop component {key}") from exc
    if asset.name != f"Raman-{key}-{HOST_VERSION}.zip":
        raise ValueError("This desktop component targets a different Raman release.")
    from vibrational_finder.plugins.github_catalog import active
    selected = active(sci, key)
    if selected:
        return selected[1]
    # Shared Windows packages are usable even before the first profile exists.
    bundled = root.parent / "plugins" / asset.name
    if bundled.exists() or (root / "toolkit/installer.ini").is_file():
        if not asset.valid(bundled):
            raise ValueError(f"{asset.name}: missing or damaged plugin. Run the installer again.")
        return bundled
    portable = root / "plugins" / asset.name
    if asset.valid(portable):
        return portable
    pool = raman_profile_root(sci) / "components" / "archives"
    if not acquire:
        path = pool / asset.sha256 / asset.name
        if not asset.valid(path):
            raise ValueError(f"{asset.name} not installed or damaged.")
        return path
    folder = os.environ.get("RAMAN_COMPONENT_DIR")
    url = f"{GITHUB_URL}/releases/download/v{HOST_VERSION}/{asset.name}"
    if folder:
        local = Path(folder) / asset.name
    else:
        # Sidecar ZIPs are still checked against the exact embedded release pins.
        local = next((base / asset.name for base in (pool / "inbox", root.parent)
                      if (base / asset.name).is_file()), None)
    return asset.obtain(pool, url, local=local, stop=stop)


def valid_qt_member(name):
    return bool(re.fullmatch(r"ui/[A-Za-z0-9_]+\.py|ui/assets/[A-Za-z0-9_-]+\.svg|apps/finder_gui_next\.py", name))


@contextmanager
def qt_renderer():
    """Mount only the official, build-pinned renderer for this desktop process."""
    import vibrational_finder
    import vibrational_finder.apps
    from vibrational_finder.core.app_paths import sci_runtime_root

    root = host_root()
    if not (root / "toolkit/components.json").is_file():
        yield  # Full source checkout or bundled desktop.
        return
    archive = component(root, sci_runtime_root(), "qt", acquire=False)
    with TemporaryDirectory(prefix="raman-qt-") as folder:
        with ZipFile(archive) as plugin:
            if json.loads(plugin.read("plugin.json")) != {
                "id": "raman.qt", "slot": "ui.frontend", "host": HOST_VERSION, "api": 1,
            }:
                raise ValueError("Incompatible Qt desktop plugin.")
            for name in plugin.namelist():
                if name in {"plugin.json", "update.json"}:
                    continue
                if not valid_qt_member(name):
                    raise ValueError("Unexpected Qt desktop file.")
                plugin.extract(name, folder)
        # A shell can update adapters shipped with the native renderer.
        # Never replace the views of a separately selected Qt plugin.
        views = Path(__file__).with_name("_qt_views")
        if views.is_dir() and archive == root.parent / "plugins" / f"Raman-qt-{HOST_VERSION}.zip":
            for module in ("plugin_manager_dialog.py", "deferred_updates.py", "project_document_actions.py",
                           "instruments.py", "frontend_settings.py", "finder_menu.py", "spectrum_processing_actions.py",
                           "publication_export_actions.py", "plugin_permissions_dialog.py", "reference_card_editor.py",
                           "finder_top_toolbar.py", "observed_spectrum_actions.py", "plot_display_actions.py",
                           "context_help.py", "context_help_topics.py", "learning_help.py", "candidate_workspace.py",
                           "analysis_windows.py", "plugin_panel_view.py", "plugin_plot_layers.py", "rest_connection_dialog.py", "plugin_presentation_actions.py", "source_settings_panel.py", "source_management_jobs.py", "user_reference_library.py"):
                (Path(folder) / "ui" / module).write_bytes((views / module).read_bytes())
        apps = str(Path(folder) / "apps")
        # Older in-place installations may still contain the former built-in UI.
        vibrational_finder.__path__.insert(0, folder)
        # Updated shell wheels supply the startup adapter for the pinned Qt views.
        if os.environ.get("RAMAN_HOST_ROOT") and Path(__file__).with_name("finder_gui_next.py").is_file():
            vibrational_finder.apps.__path__.append(apps)
        else:
            vibrational_finder.apps.__path__.insert(0, apps)
        try:
            yield
        finally:
            vibrational_finder.apps.__path__.remove(apps)
            vibrational_finder.__path__.remove(folder)
