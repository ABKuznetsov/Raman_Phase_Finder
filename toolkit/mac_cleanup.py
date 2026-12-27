"""One-time macOS housekeeping after a successful desktop setup."""
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from setup_runtime import _probe, _setup_lock, environment_info, packaged_wheels, project_config
from vibrational_finder.core.app_paths import raman_profile_root
from vibrational_finder.metadata import APP_VERSION


def release_wheels(root, python, log):
    """Retire only verified wheel archives. Sci/env may link to Resources/python."""
    tools = root / "toolkit"
    manifest = tools / "offline-runtime.json"
    if (sys.platform != "darwin" or root.parent.name != "Resources"
            or root.parent.parent.name != "Contents" or root.parent.parent.parent.suffix != ".app"
            or (root.parent.parent / "_CodeSignature").exists() or root.is_symlink()
            or tools.is_symlink() or manifest.is_symlink() or not manifest.is_file()
            or not os.access(tools, os.W_OK)):
        return 0
    log.parent.mkdir(parents=True, exist_ok=True)
    with _setup_lock(log.parent):
        info = environment_info(python)
        folder = packaged_wheels(root, info.get("python", ""), verify=True)
        if not folder or folder.name != "offline-macos-arm64":
            return 0
        files = list(folder.iterdir())
        if not files or any(f.is_symlink() or not f.is_file() or f.suffix != ".whl" for f in files):
            return 0
        for file in files:
            name = re.sub(r"[-_.]+", "-", file.name.split("-", 1)[0].lower())
            if not info.get(name):
                return 0
        project = project_config(root)["project"]
        requirements = list(project["dependencies"])
        for group in ("qt", "formats", "figure-export", "plugin-catalog"):
            requirements.extend(project["optional-dependencies"][group])
        if not _probe(python, requirements, "qt", python_range=project["requires-python"], log_path=log):
            return 0
        size = sum(f.stat().st_size for f in files)
        # Withdraw the offline offer before removing files. Never follow a symlink.
        with TemporaryDirectory(dir=tools, prefix=".retire-") as tmp:
            hidden = Path(tmp) / manifest.name
            manifest.rename(hidden)
            try:
                folder.rename(Path(tmp) / folder.name)
            except OSError:
                hidden.rename(manifest)
                raise
        return size


def _identity(path):
    stat = path.lstat()
    return f"{stat.st_dev}:{stat.st_ino}:{stat.st_size}:{int(stat.st_mtime)}"


_DIALOG = """
on run argv
    set response to display dialog (item 1 of argv) with title "Raman Phase Finder" buttons {item 2 of argv, item 3 of argv} default button 1 cancel button 1
    return button returned of response
end run
"""


def offer_trash(receipt, language):
    if receipt.is_symlink() or not receipt.is_file():
        return
    identity, filename = receipt.read_text(encoding="utf-8").splitlines()
    path = Path(filename)
    if (not path.is_absolute() or path.is_symlink() or not path.is_file()
            or not re.fullmatch(r"Raman_Phase_Finder_macOS_" + re.escape(APP_VERSION)
                                + r"_(Full|Light)(?: \([0-9]+\))?\.pkg", path.name)
            or _identity(path) != identity):
        receipt.unlink(missing_ok=True)
        return
    ru = language == "ru"
    keep, remove = ("Оставить", "В Корзину") if ru else ("Keep", "Move to Trash")
    question = ("Настройка завершена. Переместить установщик в Корзину?" if ru else
                "Setup is complete. Move the installer to Trash?")
    size = f"{path.stat().st_size / 1048576:.1f} " + ("МиБ" if ru else "MiB")
    note = ("Для повторной установки без интернета сохраните файл." if ru else
            "Keep this file if you want to reinstall offline.")
    text = f"{question}\n\n{path}\n{size}\n\n{note}"
    receipt.unlink()
    answer = subprocess.run(["/usr/bin/osascript", "-e", _DIALOG, text, keep, remove],
                            capture_output=True, text=True)
    if answer.returncode or answer.stdout.strip() != remove or _identity(path) != identity:
        return
    if Path("/usr/bin/trash").is_file():
        subprocess.run(["/usr/bin/trash", str(path)], check=True)
    else:
        script = 'on run argv\n tell application "Finder" to delete (POSIX file (item 1 of argv) as alias)\nend run'
        subprocess.run(["/usr/bin/osascript", "-e", script, str(path)], check=True)


def finish(root, sci, python, log, language, full, prompt):
    if sys.platform != "darwin":
        return
    for action in (lambda: full and release_wheels(root, python, log),
                   lambda: prompt and offer_trash(raman_profile_root(sci) / ".installer-origin", language)):
        try:
            action()
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as error:
            print(f"Raman setup cleanup: {error}", file=sys.stderr)
