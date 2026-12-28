"""Immutable per-user releases. Switch one pointer only after a successful probe."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, asdict
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZipFile, BadZipFile

from .core.app_paths import system_path, host_root, raman_profile_root, sci_runtime_root, shared_updates, shared_archive
from .core.scientific_core_runtime import BUNDLED_CORE, BUNDLED_DIGEST, CORE_VERSION
from .component_version import VERSION, version_key
from .metadata import APP_VERSION, HOST_VERSION

PARTS = ("shell", "core")
# Older launchers pass only the host version when mounting a downloaded shell.
BASE = {"shell": os.environ.get("RAMAN_BUNDLED_SHELL",
                                HOST_VERSION if "RAMAN_HOST_VERSION" in os.environ else APP_VERSION),
        "core": BUNDLED_CORE}
RUNNING = {"shell": APP_VERSION, "core": CORE_VERSION}
LIMIT = {"shell": 24 << 20, "core": 8 << 20}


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
        legacy = folder() / self.digest / self.name
        if shared_updates() and not legacy.is_file():
            return host_root() / "layers" / self.part / self.digest / "package.whl"
        return legacy

    @property
    def source(self):
        return folder() / self.digest / "Vibrational_Finder"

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
        if base.resolve() != system_path(base.absolute()):
            raise ValueError("Invalid shell directory")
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
        if self.path.name != "package.whl":
            atomic(self.path, payload)
        elif not self.path.exists():
            with tempfile.TemporaryDirectory(dir=folder()) as directory:
                temp = Path(directory) / self.name
                temp.write_bytes(payload)
                shared_archive("layers", self.part, self.digest, self.digest, source=temp)
        if self.part == "shell" and not self.source.exists():
            self.source.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=self.source.parent) as temp:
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


def launch_pin(data, part):
    item = pin(data, part)
    # An installed upgrade may share a profile with an older downloaded pair.
    if item and version_key(item.version) < version_key(BASE[part]):
        return None
    # A Windows repair can ship fixes for the same shell release. Do not mask
    # them with a previously downloaded copy or change the saved rollback data.
    if (item and part == "shell" and os.name == "nt" and item.version == BASE[part]
            and (host_root() / "toolkit/installer.ini").is_file()):
        return None
    # Older 1.0.6 preview shells override only some Qt modules. Pairing these
    # with a new renderer breaks import of the shared panel API on startup.
    if (item and part == "shell" and version_key(HOST_VERSION) >= version_key("1.0.6") and
            version_key(item.version) < version_key("1.0.6.post8") and
            (host_root() / "toolkit/installer.ini").is_file()):
        return None
    return item


def selected(part):
    item = launch_pin(state(), part)
    return item.version if item else BASE[part]


def _apply(env, pins):
    shell, core = pins["shell"], pins["core"]
    env["RAMAN_HOST_ROOT"] = str(host_root())
    env["RAMAN_HOST_VERSION"] = HOST_VERSION
    env["RAMAN_BUNDLED_SHELL"] = BASE["shell"]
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
            item = launch_pin(data, part)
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
from vibrational_finder.scientific_results_controller import ScientificResultsController
from vibrational_finder import component_store, component_updates
with tempfile.TemporaryDirectory() as work:
    os.environ["IR_RAMAN_SCI_ROOT"] = work
    os.environ["IR_RAMAN_DATA_DIR"] = work
    os.environ["IR_RAMAN_PHASE_FINDER_CACHE_DIR"] = work
    path = Path(work) / "sample.xy"
    path.write_text("100 7\\n200 15\\n300 4\\n")
    with FrontendSession([str(path)], None) as host:
        results = ScientificResultsController(host._document)
        source = results.capture_spectrum(host._document.active_spectrum().id)
        maximum, _ = results.summarize_spectrum(source)
        saved = host._document.prepare_save(path.with_suffix(".rpff"), overwrite=False).write()
        state = load_project(saved)
        if (list(state.raman_spectra[0].y) != [7,15,4] or
                not any(a.ref == maximum and a.payload.value == 15 for a in state.artifacts)):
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


def change(part, action, item=None, payload=None, *, source=None, keep_previous=True):
    if part not in PARTS:
        raise ValueError("Unknown component")
    with _lock():
        data = state(strict=True)
        current = launch_pin(data, part)
        old = data.get(part, {})
        if action == "install":
            if item.part != part or version_key(item.version) <= version_key(selected(part)):
                raise ValueError("This release is no longer newer.")
            item.stage(payload)
        elif action == "rollback" and "previous" in data.get(part, {}):
            requested = item
            item = pin(data, part, "previous")
            if payload is not None:
                if requested != item or item is None:
                    raise ValueError("The previous version changed.")
                item.stage(payload)
            source = old.get("previous_source")
        elif action == "reset":
            item = None
        else:
            raise ValueError("No previous version")
        if item and version_key(item.version) < version_key(BASE[part]):
            raise ValueError("This version predates the bundled component.")
        pins = {k: item if k == part else launch_pin(data, k) for k in PARTS}
        _probe(pins)
        data[part] = {"selected": asdict(item) if item else None,
                      "previous": asdict(current) if current else None,
                      "source": source, "previous_source": old.get("source")}
        # A running process may still import files from the previous directory.
        # Only retire explicitly declined copies after a successful restart.
        retired = old.get("retired", [])
        if current and not keep_previous:
            if not old.get("source") and part == "core":
                raise ValueError("No verified download link for this Core version. Keep a local copy.")
            if not old.get("source"):
                from .metadata import GITHUB_URL
                data[part]["previous_source"] = [f"{GITHUB_URL}/releases/download/v{current.version}/{current.name}",
                                                  current.path.stat().st_size]
            retired = [*retired, asdict(current)]
        data[part]["retired"] = [entry for entry in retired if entry != data[part]["selected"]]
        atomic(folder() / "active.json", json.dumps(data).encode())


def retire_downloads():
    """Keep bundled files, the running version and everything outside verified release trees."""
    with _lock():
        data = state(strict=True)
        changed = False
        for part in PARTS:
            record = data.get(part, {})
            selected_pin = pin(data, part)
            if RUNNING[part] != (selected_pin.version if selected_pin else BASE[part]):
                continue
            for entry in list(record.get("retired", ())):
                old = Pin(**entry)
                root = old.path.parent
                if (old.part != part or old.version == RUNNING[part] or root.resolve() != system_path(root.absolute())
                        or (selected_pin and old.digest == selected_pin.digest)):
                    continue
                if old.path.exists():
                    old.verify()
                    if old.path.name == "package.whl":
                        try:
                            shared_archive("layers", part, old.digest, old.digest)
                        except OSError:
                            # Do not keep asking for elevation on each startup.
                            record["retired"].remove(entry)
                            changed = True
                            continue
                    else:
                        old.path.unlink()
                    if part == "shell":
                        shutil.rmtree(old.source)
                    try:
                        old.source.parent.rmdir()
                    except OSError:
                        pass
                record["retired"].remove(entry)
                changed = True
        if changed:
            atomic(folder() / "active.json", json.dumps(data).encode())
