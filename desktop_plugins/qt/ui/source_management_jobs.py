from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QObject, Signal, Slot

from vibrational_finder.interface_model import database_guide as db
from vibrational_finder.services.source_management import SpectroscopySourceManager
from vibrational_finder.services.source_settings import SourceSettings
from vibrational_finder.ui.background_task import BackgroundTaskHandle, BackgroundTaskLane


class SourceManagementJobController(QObject):
    """Run one source mutation at a time and suppress cancelled delivery."""

    pending = Signal(str, str)
    succeeded = Signal(str, str, object)
    failed = Signal(str, str, str, str)
    cancelled = Signal(str, str)
    runningChanged = Signal(bool)
    _download_progress = Signal(object, str)

    def __init__(
        self,
        manager: SpectroscopySourceManager | SourceSettings,
        parent: QObject | None = None,
        *,
        handle_factory: Callable[..., BackgroundTaskHandle] = BackgroundTaskHandle,
        lane: BackgroundTaskLane | None = None,
    ) -> None:
        super().__init__(parent)
        self.manager = manager
        self._handle_factory = handle_factory
        self._lane = lane if lane is not None else BackgroundTaskLane()
        self._current: BackgroundTaskHandle | None = None
        self._current_context: tuple[str, str] | None = None
        self._handles: list[BackgroundTaskHandle] = []
        self._download_progress.connect(self._display_progress)

    def start(self, name: str, operation: str, package_key: str | tuple[str, str] | None = None) -> BackgroundTaskHandle:
        manager = self.manager
        return self._start(name, operation, lambda _handle: self._run(manager, name, operation, package_key))

    def start_downloads(self, choices) -> BackgroundTaskHandle:
        manager = self.manager

        def task(handle):
            return db.download_collections(manager, choices, lambda label: self._download_progress.emit(handle, label))

        return self._start(" + ".join(item.name for item in choices), db.OPERATION, task)

    @Slot(object, str)
    def _display_progress(self, handle, label):
        if handle is self._current:
            self.pending.emit(label, db.OPERATION)

    def _start(self, name, operation, task) -> BackgroundTaskHandle:
        self.cancel()
        handle = self._handle_factory(lambda: task(handle), self)
        self._current = handle
        self._current_context = (name, operation)
        self._handles.append(handle)
        handle.finished.connect(lambda result, active=handle: self._finished(active, result))
        handle.failed.connect(lambda message, details, active=handle: self._failed(active, message, details))
        handle.drained.connect(lambda active=handle: self._drained(active))
        self.pending.emit(name, operation)
        if self._current is handle:
            self.runningChanged.emit(True)
        self._lane.submit(handle, label="Reference source maintenance")
        return handle

    @staticmethod
    def _run(manager: SpectroscopySourceManager | SourceSettings, name: str, operation: str, package_key: str | tuple[str, str] | None) -> object:
        return manager.operate(name, operation, package_key)

    def cancel(self) -> None:
        if self._current is None:
            return
        handle = self._current
        context = self._current_context
        self._current = None
        self._current_context = None
        self._lane.cancel(handle)
        if context is not None:
            self.cancelled.emit(*context)
        self.runningChanged.emit(False)

    def is_running(self) -> bool:
        return self._current is not None

    def _finished(self, handle: BackgroundTaskHandle, result: object) -> None:
        if handle is not self._current or self._current_context is None:
            return
        name, operation = self._current_context
        self._current = None
        self._current_context = None
        self.runningChanged.emit(False)
        self.succeeded.emit(name, operation, result)

    def _failed(self, handle: BackgroundTaskHandle, message: str, details: str) -> None:
        if handle is not self._current or self._current_context is None:
            return
        name, operation = self._current_context
        self._current = None
        self._current_context = None
        self.runningChanged.emit(False)
        self.failed.emit(name, operation, message, details)

    def _drained(self, handle: BackgroundTaskHandle) -> None:
        if handle in self._handles:
            self._handles.remove(handle)
        if handle is self._current:
            self._current = None
            context, self._current_context = self._current_context, None
            if context is not None:
                self.cancelled.emit(*context)
            self.runningChanged.emit(False)

    def shutdown(self, timeout_ms: int = 5000) -> bool:
        self.cancel()
        handles = list(self._handles)
        for handle in handles:
            self._lane.cancel(handle)
        if not handles:
            return True
        per_handle = max(1, timeout_ms // len(handles))
        results = [handle.wait(per_handle) for handle in handles]
        self._handles = [handle for handle in self._handles if handle.is_running()]
        return all(results)
