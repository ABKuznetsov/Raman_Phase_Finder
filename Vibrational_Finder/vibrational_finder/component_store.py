"""Immutable per-user releases. Switch one pointer only after a successful probe."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, asdict
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from zipfile import ZipFile, BadZipFile

from .core.app_paths import host_root, raman_profile_root, sci_runtime_root
from .core.scientific_core_runtime import BUNDLED_CORE, BUNDLED_DIGEST, CORE_VERSION
from .metadata import APP_VERSION, HOST_VERSION

PARTS = ("shell", "core")
BASE = {"shell": HOST_VERSION, "core": BUNDLED_CORE}
RUNNING = {"shell": APP_VERSION, "core": CORE_VERSION}
LIMIT = {"shell": 24 << 20, "core": 8 << 20}
VERSION = re.compile(r"(\d{1,6})\.(\d{1,6})\.(\d{1,6})(?:(a|b|rc|\.post)(\d{1,6}))?", re.ASCII)


def version_key(value):
    match = VERSION.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise ValueError("Invalid version")
    a, b, c, tag, n = match.groups()
    return int(a), int(b), int(c), {"a": 0, "b": 1, "rc": 2, None: 3, ".post": 4}[tag], int(n or 0)


def folder():
    return raman_profile_root(sci_runtime_root()) / "components" / "versions" / HOST_VERSION


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            handle.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


@contextmanager
def file_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _lock():
    return file_lock(folder() / "change.lock")


@dataclass(frozen=True)
class Pin:
    part: str
    version: str
    digest: str

    def __post_init__(self):
        if self.part not in PARTS or not re.fullmatch("[0-9a-f]{64}", self.digest):
            raise ValueError("Invalid release pin")
        version_key(self.version)

    @property
    def name(self):
        project = "raman_shell" if self.part == "shell" else "scientific_core"
        return f"{project}-{self.version}-py3-none-any.whl"

    @property
    def path(self):
        return folder() / self.digest / self.name

    @property
    def source(self):
        return self.path.parent / "Vibrational_Finder"

    def verify(self):
        if self.path.is_symlink() or self.path.stat().st_size > LIMIT[self.part]:
            raise ValueError("Invalid wheel")
        if sha256(self.path.read_bytes()).hexdigest() != self.digest:
            raise ValueError("SHA-256 mismatch")
        if self.part == "shell":
            self._tree()

    def _tree(self, destination=None):
        # Never import a stale, modified or extra file from a cached shell.
        base = destination or self.source
        expected = set()
        with ZipFile(self.path) as archive:
            members = archive.infolist()
            if len(members) > 2500 or sum(m.file_size for m in members) > 64 << 20:
                raise ValueError("Oversized shell")
            for item in members:
                name = item.filename
                if name.startswith(f"raman_shell-{self.version}.dist-info/"):
                    continue
                if not re.fullmatch(r"vibrational_finder/(?:[A-Za-z0-9_]+/)*[A-Za-z0-9_-]+\.(?:py|png|txt)", name):
                    raise ValueError("Invalid shell member")
                path = base / name
                if path in expected or path.is_symlink() or not path.resolve().is_relative_to(base.resolve()):
                    raise ValueError("Invalid shell path")
                expected.add(path)
                payload = archive.read(item)
                if destination:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(payload)
                elif path.stat().st_size != len(payload) or path.read_bytes() != payload:
                    raise ValueError("Modified shell")
        if base / "vibrational_finder/__init__.py" not in expected:
            raise ValueError("Missing shell")
        if not destination and any(p.is_symlink() or (p.is_file() and p not in expected) for p in base.rglob("*")):
            raise ValueError("Unexpected shell file")

    def stage(self, payload):
        if len(payload) > LIMIT[self.part] or sha256(payload).hexdigest() != self.digest:
            raise ValueError("SHA-256 mismatch")
        atomic(self.path, payload)
        if self.part == "shell" and not self.source.exists():
            with tempfile.TemporaryDirectory(dir=self.path.parent) as temp:
                tree = Path(temp) / "source"
                self._tree(tree)
                tree.rename(self.source)
        self.verify()


def state(*, strict=False):
    path = folder() / "active.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Invalid version state")
        for key in PARTS:
            pin(data, key)
            pin(data, key, "previous")
        return data
    except FileNotFoundError:
        return {}
    except (ValueError, TypeError, AttributeError):
        if strict:
            raise ValueError("Invalid version state")
        return {}


def pin(data, part, field="selected"):
    record = data.get(part, {}).get(field)
    if record is None:
        return None
    value = Pin(**record)
    if value.part != part:
        raise ValueError("Component mismatch")
    return value


def selected(part):
    item = pin(state(), part)
    return item.version if item else BASE[part]


def _apply(env, pins):
    shell, core = pins["shell"], pins["core"]
    env["RAMAN_HOST_ROOT"] = str(host_root())
    env["RAMAN_HOST_VERSION"] = HOST_VERSION
    env["RAMAN_BUNDLED_CORE"] = json.dumps([BUNDLED_CORE, BUNDLED_DIGEST])
    env.pop("RAMAN_CORE_PIN", None)
    if core:
        env["RAMAN_CORE_PIN"] = json.dumps([str(core.path), core.version, core.digest])
    if shell:
        env["PYTHONPATH"] = str(shell.source) + os.pathsep + env["PYTHONPATH"]


def configure_launch(env):
    env.pop("RAMAN_VERSION_WARNING", None)
    pins = dict.fromkeys(PARTS)
    try:
        data = state(strict=True)
        for part in PARTS:
            item = pin(data, part)
            if item:
                item.verify()
            pins[part] = item
    except (ValueError, KeyError, TypeError, AttributeError, OSError, BadZipFile, RuntimeError) as exc:
        # A pair that has not been tested together is never chosen on recovery.
        pins = dict.fromkeys(PARTS)
        env["RAMAN_VERSION_WARNING"] = str(exc)[:240]
    _apply(env, pins)


_PROBE = """
import sys, os, tempfile
from pathlib import Path
sys.path.insert(0, os.environ["PYTHONPATH"].split(os.pathsep)[0])
from vibrational_finder.metadata import APP_VERSION
from vibrational_finder.core.scientific_core_runtime import CORE_VERSION, require_scientific_core
if [APP_VERSION, CORE_VERSION] != sys.argv[1:]:
    raise ValueError("Unexpected component version")
require_scientific_core()
from vibrational_finder.core.task_runtime import run_core_task
from vibrational_finder.apps.frontend_session import FrontendSession
from vibrational_finder.io.project_io import load_project
from vibrational_finder import component_store, component_updates
with tempfile.TemporaryDirectory() as work:
    os.environ["IR_RAMAN_SCI_ROOT"] = work
    os.environ["IR_RAMAN_DATA_DIR"] = work
    os.environ["IR_RAMAN_PHASE_FINDER_CACHE_DIR"] = work
    path = Path(work) / "sample.xy"
    path.write_text("100 7\\n200 15\\n300 4\\n")
    with FrontendSession([str(path)], None) as host:
        saved = host._document.prepare_save(path.with_suffix(".rpff"), overwrite=False).write()
        if list(load_project(saved).raman_spectra[0].y) != [7,15,4]:
            raise ValueError("Project round trip failed")
"""


def _probe(pins):
    for item in pins.values():
        if item:
            item.verify()
    env = dict(os.environ, IR_RAMAN_OFFLINE="1", PYTHONPATH=str(host_root() / "Vibrational_Finder"))
    _apply(env, pins)
    versions = [pins[k].version if pins[k] else BASE[k] for k in PARTS]
    result = subprocess.run([sys.executable, "-IB", "-c", _PROBE, *versions], env=env,
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise ValueError("Compatibility check failed. " + result.stderr.decode(errors="replace")[-240:])


def change(part, action, item=None, payload=None):
    if part not in PARTS:
        raise ValueError("Unknown component")
    with _lock():
        data = state()
        current = pin(data, part)
        if action == "install":
            if item.part != part or version_key(item.version) <= version_key(selected(part)):
                raise ValueError("This release is no longer newer.")
            item.stage(payload)
        elif action == "rollback" and "previous" in data.get(part, {}):
            item = pin(data, part, "previous")
        elif action == "reset":
            item = None
        else:
            raise ValueError("No previous version")
        pins = {k: item if k == part else pin(data, k) for k in PARTS}
        _probe(pins)
        data[part] = {"selected": asdict(item) if item else None,
                      "previous": asdict(current) if current else None}
        atomic(folder() / "active.json", json.dumps(data).encode())
