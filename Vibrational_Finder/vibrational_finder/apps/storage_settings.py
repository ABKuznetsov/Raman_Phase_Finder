"""Read-only inventory and explicit, snapshot-based cleanup for Raman desktops."""
from __future__ import annotations

from collections import Counter
from concurrent.futures import Future
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import stat
from threading import Thread
from time import time

from vibrational_finder.core.app_paths import system_path
from vibrational_finder.core.app_paths import host_root, raman_profile_root, sci_runtime_root, shared_plugins_root
from vibrational_finder.interface_model.language import tr


def background(operation, *args):
    """No widgets or event-loop callbacks on the worker thread."""
    future = Future()

    def run():
        try:
            future.set_result(operation(*args))
        except Exception as exc:
            future.set_exception(exc)

    Thread(target=run, daemon=True, name="Raman storage").start()
    return future


def size_text(size):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:g} {tr(unit)}" if unit == "B" else f"{size:.2f} {tr(unit)}"
        size /= 1024


def _safe(st):
    return not (stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _regular_tree(path):
    path = system_path(path)
    return all(_safe(item.lstat()) for item in (path, *path.parents))


def _files(folder, errors, excluded=()):
    try:
        with os.scandir(folder) as listing:
            for entry in listing:
                if excluded and Path(entry.path) in excluded:
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                    if not _safe(info):
                        errors.append(entry.path)
                    elif stat.S_ISDIR(info.st_mode):
                        yield from _files(Path(entry.path), errors, excluded)
                    elif stat.S_ISREG(info.st_mode):
                        yield Path(entry.path), info
                except OSError:
                    errors.append(entry.path)
    except OSError:
        errors.append(str(folder))


def _category(area, parts):
    first, *rest = parts
    if area == "env":
        return "Shared Python environment"
    if area == "app":
        if first in ("plugins", "desktop_plugins"):
            return "Installed plugins"
        if first == "layers" or parts[:2] == ("raman", "layers"):
            return "Shell and Core updates"
        return "Application files"
    if first in ("updates", "logs", "components", "python"):
        return {"updates": "Downloads", "logs": "Logs", "components": "Components and rollback",
                "python": "Bundled Python"}[first]
    if first == "data" and rest:
        first, *rest = rest
    if first == "cache" and rest:
        item = rest[0]
        if item == "user_references":
            return "Personal references"
        if item.startswith(("workspace-", "edit-", "map-")) or item == "temp":
            return "Temporary projects and recovery"
        if item in ("rruff", "rod", "wurm", "openspecy"):
            return "Reference databases"
        if "-before-restore-" in item:
            return "Database backups"
        return "Calculation and display cache"
    if first in ("amcr", "plugins", "plugin-workers"):
        return "Plugin data and calculations"
    if first in ("matplotlib", "cache"):
        return "Calculation and display cache"
    return "Settings and other files"


def _disposable(parts, info):
    if len(parts) == 3 and parts[0] == "updates" and re.fullmatch("[0-9a-f]{64}", parts[1]):
        name = parts[2]
        if name == "plugin.zip":
            return "Downloaded plugin archives"
        if re.fullmatch(r"raman[_-]phase[_-]finder[_-][\w.+-]+\.(exe|msi|pkg)", name):
            return "Downloaded installers"
    if parts[:-1] in (("matplotlib",), ("data", "cache", "matplotlib")):
        if re.fullmatch(r"fontlist-v\d+\.json", parts[-1]):
            return "Regenerable cache"
    if parts[:3] == ("data", "cache", "numba") and parts[-1].endswith((".nbc", ".nbi")):
        return "Regenerable cache"
    if parts[:-1] == ("logs",) and re.fullmatch(r"[\w.-]+\.log(?:\.\d+)?", parts[-1]):
        if info.st_mtime < time() - 7 * 86400:
            return "Logs older than 7 days"
    return None


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@dataclass(frozen=True)
class Candidate:
    path: Path
    category: str
    stamp: tuple

    @property
    def size(self):
        return self.stamp[2]


@dataclass(frozen=True)
class Report:
    profile: Path
    areas: tuple
    files: tuple[Candidate, ...]
    skipped: int

    def options(self):
        totals = Counter()
        for item in self.files:
            totals[item.category] += item.size
        return sorted(totals.items())

    def plan(self, selected):
        return tuple(item for item in self.files if item.category in selected)


def inventory():
    sci = sci_runtime_root().absolute()
    profile = raman_profile_root(sci)
    installed = shared_plugins_root()
    program = installed.parent if installed else host_root()
    areas, files, errors = [], [], []
    for area, name, root in (("profile", "Raman Phase Finder", profile),
                             ("app", "Program folder", program.absolute()),
                             ("env", "Sci · env", sci / "env")):
        totals = Counter()
        # A custom installation may put the app, env and apps in one folder.
        # Count only Raman's own profile and never walk other Sci profiles.
        exclude = (sci / "env", sci / "apps") if area == "app" else ()
        try:
            if _regular_tree(root):
                for path, info in _files(root, errors, exclude):
                    parts = tuple(s.casefold() for s in path.relative_to(root).parts)
                    totals[_category(area, parts)] += info.st_size
                    if area == "profile" and (kind := _disposable(parts, info)):
                        current = path.lstat()
                        if _safe(current) and current.st_nlink == 1 and stat.S_ISREG(current.st_mode):
                            files.append(Candidate(path, kind, _stamp(current)))
            else:
                errors.append(str(root))
        except FileNotFoundError:
            pass
        except OSError:
            errors.append(str(root))
        areas.append((name, root, totals))
    return Report(profile, tuple(areas), tuple(files), len(errors))


def confirmation(plan):
    sample = "\n".join(f"{item.path.name}  ·  {size_text(item.size)}" for item in plan[:5])
    if len(plan) > 5:
        sample += "\n…"
    return (tr("Delete {count} files permanently ({size})?").format(
        count=len(plan), size=size_text(sum(item.size for item in plan)))
        + "\n\n" + "\n".join(sorted({tr(item.category) for item in plan}))
        + "\n" + sample
        + "\n\n" + tr("Removed downloads may need to be downloaded again."))


def clean(report, selected):
    """Never re-enumerate to delete. Only remove the exact unchanged files reviewed."""
    root = raman_profile_root(sci_runtime_root().absolute())
    if report.profile != root:
        raise ValueError(tr("The storage location has changed."))
    count = removed = skipped = 0
    for item in report.plan(selected):
        path = item.path
        try:
            parts = tuple(s.casefold() for s in path.relative_to(root).parts)
            if ".." in parts or not _regular_tree(path):
                raise ValueError
            info = path.lstat()
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or _stamp(info) != item.stamp
                    or _disposable(parts, info) != item.category):
                raise ValueError
            if parts[0] == "updates":
                with path.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != parts[1]:
                        raise ValueError
            if not _regular_tree(path) or _stamp(path.lstat()) != item.stamp:
                raise ValueError
            path.unlink()
            removed += item.size
            count += 1
        except (ValueError, OSError):
            skipped += 1
    return tr("Removed {count} files ({size}). Skipped {skipped}.").format(
        count=count, size=size_text(removed), skipped=skipped)
