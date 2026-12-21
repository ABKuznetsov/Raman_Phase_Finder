from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, Signal

from vibrational_finder.core.task_manager import TaskSnapshot
from vibrational_finder.ui.background_task import BackgroundTaskHandle, BackgroundTaskLane


class AnalysisJobController(QObject):
    """Own analysis jobs and suppress cancelled or revision-stale outcomes."""

    pending = Signal(object)
    progress = Signal(int, str)
    succeeded = Signal(object)
    failed = Signal(str, str)
    failed_for_request = Signal(object, str, str)
    cancelled = Signal()
    stale = Signal(object)
    runningChanged = Signal(bool)

    def __init__(
        self,
        analysis_controller: Any,
        parent: QObject | None = None,
        *,
        handle_factory: Callable[..., BackgroundTaskHandle] = BackgroundTaskHandle,
        lane: BackgroundTaskLane | None = None,
        task_label: str = "Scientific analysis",
    ) -> None:
        super().__init__(parent)
        self.analysis_controller = analysis_controller
        self._handle_factory = handle_factory
        self._lane = lane if lane is not None else BackgroundTaskLane()
        self._task_label = task_label
        self._current: BackgroundTaskHandle | None = None
        self._applying: BackgroundTaskHandle | None = None
        self._handles: list[BackgroundTaskHandle] = []

    def start(
        self, request: object, *, task_label: str | None = None, after_result: bool = False,
    ) -> BackgroundTaskHandle:
        after = self._applying if after_result else None
        if after_result and after is None:
            raise RuntimeError("A continuation can only be queued while applying its predecessor's result.")
        if self._current is not None:
            self._cancel_current(emit_signal=True)
        controller = self.analysis_controller
        handle = self._handle_factory(lambda: controller.run(request), self)
        self._current = handle
        self._handles.append(handle)
        handle.finished.connect(lambda outcome, active=handle: self._finished(active, outcome))
        handle.failed.connect(lambda message, details: self._failed(handle, request, message, details))
        handle.drained.connect(lambda active=handle: self._drained(active))
        self.pending.emit(request)
        if self._current is handle:
            self.progress.emit(0, "Searching spectroscopy references")
        if self._current is handle:
            self.runningChanged.emit(True)
        self._lane.submit(handle, label=self._task_label if task_label is None else task_label, after=after)
        return handle

    def cancel(self) -> None:
        self._cancel_current(emit_signal=True)

    def _cancel_current(self, *, emit_signal: bool) -> None:
        handle = self._current
        if handle is None:
            return
        self._current = None
        self._lane.cancel(handle)
        if emit_signal:
            self.cancelled.emit()
        self.runningChanged.emit(False)

    def is_running(self) -> bool:
        return self._current is not None

    def task_snapshot(self) -> TaskSnapshot | None:
        """Read the current queued or running task without calling the worker."""
        handle = self._current
        return self._lane.snapshot(handle) if handle is not None else None

    def _finished(self, handle: BackgroundTaskHandle, outcome: object) -> None:
        if handle is not self._current:
            return
        self._current = None
        self.runningChanged.emit(False)
        previous, self._applying = self._applying, handle
        try:
            applied = self.analysis_controller.apply_if_current(outcome)
        finally:
            self._applying = previous
        if applied:
            self.progress.emit(100, "Match complete")
            self.succeeded.emit(outcome)
        else:
            self.stale.emit(outcome)

    def _failed(self, handle: BackgroundTaskHandle, request: object, message: str, details: str) -> None:
        if handle is not self._current:
            return
        self._current = None
        self.runningChanged.emit(False)
        self.failed.emit(message, details)
        self.failed_for_request.emit(request, message, details)

    def _drained(self, handle: BackgroundTaskHandle) -> None:
        if handle in self._handles:
            self._handles.remove(handle)
        # A worker can stop cooperatively by itself without an outcome signal.
        if handle is self._current:
            self._current = None
            self.cancelled.emit()
            self.runningChanged.emit(False)

    def shutdown(self, timeout_ms: int = 5000) -> bool:
        self._cancel_current(emit_signal=False)
        handles = list(self._handles)
        for handle in handles:
            self._lane.cancel(handle)
        if not handles:
            return True
        per_handle = max(1, timeout_ms // len(handles))
        drained_results = [handle.wait(per_handle) for handle in handles]
        self._handles = [handle for handle in self._handles if handle.is_running()]
        return all(drained_results)
