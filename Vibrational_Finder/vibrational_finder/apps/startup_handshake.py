"""Startup notifications shared by the packaged launcher and desktop shells."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import time
from typing import Protocol


class EventProcessor(Protocol):
    def processEvents(self) -> None: ...  # noqa: N802 - Qt API


@dataclass(frozen=True, slots=True)
class StartupHandshake:
    prepared_file: Path | None
    show_signal_file: Path | None
    ready_file: Path | None
    timeout_seconds: float = 180.0

    @classmethod
    def from_environment(cls) -> StartupHandshake:
        def path(name: str) -> Path | None:
            value = os.environ.get(name, "").strip()
            return Path(value) if value else None

        return cls(
            path("IR_RAMAN_PHASE_FINDER_PREPARED_FILE"),
            path("IR_RAMAN_PHASE_FINDER_SHOW_SIGNAL_FILE"),
            path("IR_RAMAN_PHASE_FINDER_READY_FILE"),
        )

    @staticmethod
    def _write(path: Path | None, value: str) -> None:
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value, encoding="utf-8")
        except OSError:
            pass

    def mark_prepared(self) -> None:
        self._write(self.prepared_file, "prepared")

    def wait_until_show(self, app: EventProcessor | None = None) -> None:
        if self.show_signal_file is None:
            return
        deadline = time.monotonic() + self.timeout_seconds
        while not self.show_signal_file.exists() and time.monotonic() < deadline:
            if app is not None:
                app.processEvents()
            time.sleep(.05)

    def mark_ready(self) -> None:
        self._write(self.ready_file, "ready")
        from vibrational_finder import component_store as store
        from threading import Thread

        def cleanup():
            try:
                if any(store.state().get(part, {}).get("retired") for part in store.PARTS):
                    store.retire_downloads()
            except Exception:
                pass  # A busy or unverifiable version stays on disk.
        Thread(target=cleanup, name="Raman version cleanup", daemon=True).start()
