"""Copy the standalone Raman application without datasets or developer artifacts."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import zipfile
from urllib.request import urlopen
from pathlib import Path
import re
import shutil
import subprocess
import sys


_CORE_WHEEL = "Vibrational_Finder/vibrational_finder/resources/scientific_core-0.2.1b5-py3-none-any.whl"

RUNTIME_FILES = (
    "README.md", "LICENSE", "pyproject.toml", "reference_template.json",
    "icon.png", "icon.ico", "install_macos.command", "update_macos.command", "update_from_github.bat",
    "run_finder.bat", "check_windows.bat", "run_finder.command", "run_finder.sh", "run_finder_cli.bat",
    "setup_env.bat", "setup_env.command", "setup_env.sh", "launch_ir_raman_phase_finder.bat",
    "Vibrational_Finder/app.json", "toolkit/fast_start.py", "toolkit/manifest.json",
    "toolkit/setup_sci_env.bat", "toolkit/setup_sci_env.command",
    "toolkit/launch_ir_raman_phase_finder_preview.command", "toolkit/launch_ir_raman_phase_finder_preview.ps1",
    "toolkit/native_python.sh", "toolkit/native_python.ps1", "toolkit/raman_bootstrap.py", "toolkit/setup_runtime.py",
    "toolkit/seed_probe.py", "toolkit/acquire_python.sh", "toolkit/python-seeds.txt",
    "toolkit/desktop_setup.py", "toolkit/updater.py", "toolkit/runtime_candidates.py",
    _CORE_WHEEL,
    "Vibrational_Finder/vibrational_finder/resources/toolbar.png",
    "Vibrational_Finder/vibrational_finder/resources/plugin-author-guide.txt",
    "Vibrational_Finder/vibrational_finder/resources/plugin-author-worker-guide.txt",
)
SOURCE_FILES = (
    "docs/architecture.png",
    "scripts/build_plugin_catalog.py", "desktop_plugins/catalog.json", "scripts/build_shell.py", "toolkit/updates/layers.json",
    "installer/build_windows.py", "installer/macos/build_pkg.command", "installer/linux/build_deb.py",
    "installer/windows/Launcher.cs", "installer/windows/PluginInstall.cs", "installer/windows/Raman.iss",
    "installer/windows/build.ps1", "installer/windows/test-installer.ps1", "installer/windows/check_payload.py",
    "installer/windows/check_plugin.py", "installer/windows/README.md",
    "installer/README_build_installer.md", "installer/build_installer.bat",
    "toolkit/macos_frontend_bootstrap.py",
    ".gitignore", "toolkit/updates/ir_raman_phase_finder.json",
    "scripts/build_macos_pkg.command", "scripts/sanitize_macos_pkg.command",
    "scripts/stage_raman_release.py", "scripts/check_headless.py", "scripts/build_raman_plugins.py", "docs/plugin-catalog.md",
    "docs/extension-contracts.md", "docs/plugins/background-quickstart.md",
)
LEGACY_MODULES = {"apps/ftir_cli.py", "apps/finder_gui.py", "services/cif_structure_source.py", "services/jarvis_source.py"}
SUBPACKAGES = {
    "apps", "core", "interface_model", "io", "layers", "plot_export", "plugin_api", "plugin_host", "services",
    "tkinter_preview",
}


def _is_regular_source(path: Path, root: Path) -> bool:
    return path.is_file() and not path.is_symlink() and not any(
        parent.is_symlink() for parent in path.parents if parent != root
    )


def _qt_wheels(wheelhouses: Path) -> list[tuple[Path, Path]]:
    if not wheelhouses.is_dir() or wheelhouses.is_symlink():
        raise ValueError(f"Expected a local Qt wheelhouse directory: {wheelhouses}")
    files = []
    for profile in sorted(wheelhouses.iterdir()):
        if (not profile.is_dir() or profile.is_symlink()
                or not re.fullmatch(r"(arm64|x86_64)-cp31[1-4]", profile.name)):
            raise ValueError(f"Invalid Qt wheelhouse profile: {profile}")
        wheels = sorted(profile.iterdir())
        if not wheels:
            raise ValueError(f"Empty Qt wheelhouse: {profile}")
        for wheel in wheels:
            if wheel.suffix != ".whl" or not wheel.is_file() or wheel.is_symlink():
                raise ValueError(f"Unexpected file in Qt wheelhouse: {wheel}")
            files.append((wheel, Path("runtime-wheels") / profile.name / wheel.name))
    if not files:
        raise ValueError(f"Empty Qt wheelhouse: {wheelhouses}")
    return files


def plugin_sources(root: Path):
    base = root / "desktop_plugins"
    qt = base / "qt"
    files = {"apps/finder_gui_next.py": qt / "apps/finder_gui_next.py", "ui/__init__.py": qt / "ui/__init__.py"}
    for pattern in ("ui/*.py", "ui/assets/*.svg"):
        files.update((p.relative_to(qt).as_posix(), p) for p in qt.glob(pattern))
    files["update.json"] = qt / "update.json"
    return (
        ("qt", "ui.frontend", files),
        ("ru", "ui.language", {"messages.json": base / "ru/messages.json", "update.json": base / "ru/update.json"}),
    )


def desktop_plugins(root: Path, target: Path, destination: Path) -> None:
    """Build both official plugins from the same sources used by the desktop."""
    version = json.loads((root / "Vibrational_Finder/app.json").read_text())["version"]
    destination.mkdir(parents=True, exist_ok=True)
    records = {}
    for key, slot, files in plugin_sources(root):
        name = f"Raman-{key}-{version}.zip"
        metadata = {"id": f"raman.{key}", "slot": slot, "host": version, "api": 1}
        package = destination / name
        with zipfile.ZipFile(package, "w") as archive:
            entries = {"plugin.json": json.dumps(metadata).encode()}
            for path, original in files.items():
                if not _is_regular_source(original, root):
                    raise ValueError(f"Missing desktop component file: {original}")
                entries[path] = original.read_bytes().replace(b"\r\n", b"\n")
            for path, data in sorted(entries.items()):
                info = zipfile.ZipInfo(path)
                info.create_system = 3
                # Identical release hashes across OS, line endings and zlib builds.
                archive.writestr(info, data, compress_type=zipfile.ZIP_STORED)
        records[key] = {"name": name, "size_bytes": package.stat().st_size,
                        "sha256": hashlib.sha256(package.read_bytes()).hexdigest()}
    (target / "toolkit").mkdir(parents=True, exist_ok=True)
    (target / "toolkit/components.json").write_text(json.dumps(records, indent=2), encoding="utf-8")


def stage_seed(root: Path, target: Path, triplet: str, archive: Path | None) -> None:
    pins = (root / "toolkit/python-seeds.txt").read_text().splitlines()
    pin = next((row.split() for row in pins if row.split()[0] == triplet), None)
    if not pin:
        raise ValueError(f"Unsupported Python target {triplet}")
    _, sha, url = pin
    dest = target / "toolkit/python.tar.gz"
    dest.parent.mkdir(exist_ok=True)
    if archive:
        shutil.copyfile(archive, dest)
    else:
        if os.environ.get("IR_RAMAN_OFFLINE", "").strip().lower() in {"1", "on", "yes", "true"}:
            raise ValueError("Offline package builds require --python-archive")
        with urlopen(url, timeout=90) as stream, dest.open("xb") as output:
            shutil.copyfileobj(stream, output)
    with dest.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != sha:
            raise ValueError(f"Python SHA-256 mismatch for {triplet}")
    (target / "toolkit/python-target.txt").write_text(triplet + "\n", encoding="ascii")


def stage(root: Path, target: Path, *, source: bool = False, qt_wheelhouses: Path | None = None,
          plugins: Path | None = None, python_target: str | None = None, python_archive: Path | None = None) -> None:
    if target.is_symlink() or (target.exists() and any(target.iterdir())):
        raise ValueError(f"Staging directory must be empty: {target}")
    if not _is_regular_source(root / _CORE_WHEEL, root):
        raise FileNotFoundError("The bundled Scientific Core wheel is missing or not a regular file.")
    wheels = _qt_wheels(qt_wheelhouses) if qt_wheelhouses is not None else []
    target.mkdir(parents=True, exist_ok=True)
    paths = {Path(name) for name in (*RUNTIME_FILES, *(SOURCE_FILES if source else ()))}
    base = Path("Vibrational_Finder/vibrational_finder")
    folders = [base, *(base / subpackage for subpackage in SUBPACKAGES)]
    if not plugins:
        for _, _, files in plugin_sources(root):
            paths.update(p.relative_to(root) for p in files.values())
    paths.update(p.relative_to(root) for p in (root / base / "plugins").rglob("*.py"))
    if source:
        recipes = root / "plugin_packages"
        for pattern in ("*/plugin.json", "*/payload/**/*.py", "*/payload/model.json"):
            paths.update(p.relative_to(root) for p in recipes.glob(pattern))
    for folder in folders:
        paths.update(
            p.relative_to(root) for p in (root / folder).glob("*.py")
            if p.relative_to(root / base).as_posix() not in LEGACY_MODULES
        )
    if plugins:
        if source or qt_wheelhouses or plugins.resolve().is_relative_to(target.resolve()):
            raise ValueError("Keep desktop plugins outside the minimal package.")
        desktop_plugins(root, target, plugins)
    if python_target:
        stage_seed(root, target, python_target, python_archive)
        # Native entry points belong to their own installer. A source tree keeps all three.
        if "windows" in python_target:
            exclude = {".command", ".sh"}
        elif "darwin" in python_target:
            exclude = {".bat", ".ps1"}
            paths.difference_update(map(Path, ("README.md", "icon.ico", "setup_env.command", "update_macos.command")))
            paths.discard(Path("setup_env.sh"))
            paths.discard(Path("run_finder.sh"))
        else:
            exclude = {".command", ".bat", ".ps1"}
        paths = {p for p in paths if p.suffix not in exclude and p.name != "install_macos.command"}
    for relative in sorted(paths):
        original = root / relative
        if not _is_regular_source(original, root):
            continue
        output = target / relative
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(original, output)
        if output.suffix in {".command", ".sh"}:
            output.chmod(output.stat().st_mode | 0o111)
    for wheel, relative in wheels:
        output = target / relative
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(wheel, output)
    # Exercise the actual staged files, with isolated settings and no desktop toolkit.
    subprocess.run([sys.executable, "-IB", "-X", "utf8", str(Path(__file__).with_name("check_headless.py")),
                    str(target.resolve())], check=True, timeout=120)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("--desktop-plugins", type=Path, help="Build optional desktop ZIPs outside the app")
    parser.add_argument("--python-target", help="Bundle one Python+Tk target from toolkit/python-seeds.txt")
    parser.add_argument("--python-archive", type=Path, help="Use a local pinned Python archive at build time")
    parser.add_argument("--source", action="store_true", help="Also include source distribution build tools.")
    parser.add_argument("--qt-wheelhouses", type=Path, help="Bundle complete macOS Qt runtime wheelhouses.")
    args = parser.parse_args()
    stage(args.root.resolve(), args.target, source=args.source, qt_wheelhouses=args.qt_wheelhouses,
          plugins=args.desktop_plugins, python_target=args.python_target, python_archive=args.python_archive)
