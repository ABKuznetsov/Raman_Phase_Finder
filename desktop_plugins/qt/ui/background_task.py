from __future__ import annotations

from collections.abc import Callable
from collections import deque
from dataclasses import dataclass
from threading import Event
import traceback

from PySide6.QtCore import QObject, QThread, Signal

from vibrational_finder.cancellation import JobCancelled, current_cancel_event, current_task_progress
from vibrational_finder.core.task_manager import TaskManager, TaskSnapshot, TaskStatus
from vibrational_finder.core.task_runtime import run_core_task


@dataclass(slots=True)
class _Completion:
    status: TaskStatus
    result: object = None
    error: str = ""
    details: str = ""


@dataclass(slots=True)
class _CompletionSlot:
    # Written by the worker, read by the owner after QThread.finished.
    value: _Completion | None = None


class BackgroundTaskWorker(QObject):
    def __init__(
        self, task: Callable[[], object], cancel_event: Event, completion: _CompletionSlot,
        progress: Callable[[int, int | None, str], None] | None,
    ) -> None:
        super().__init__()
        self._task = task
        self._cancel_event = cancel_event
        self._completion = completion
        self._progress = progress

    def run(self) -> None:
        cancel_token = current_cancel_event.set(self._cancel_event)
        progress_token = current_task_progress.set(self._progress)
        try:
            result = run_core_task(self._task)
        except JobCancelled:
            self._completion.value = _Completion(TaskStatus.CANCELLED)
        except (Exception, SystemExit) as exc:
            self._completion.value = _Completion(TaskStatus.FAILED, error=str(exc), details=traceback.format_exc())
        else:
            self._completion.value = _Completion(TaskStatus.SUCCEEDED, result)
        finally:
            current_task_progress.reset(progress_token)
            current_cancel_event.reset(cancel_token)
            QThread.currentThread().quit()


class BackgroundTaskHandle(QObject):
    finished = Signal(object)
    failed = Signal(str, str)
    drained = Signal()

    def __init__(self, task: Callable[[], object], parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._thread = QThread(self)
        self._active = True
        self._task: Callable[[], object] | None = task
        self._cancel_event = Event()
        self._completion = _CompletionSlot()
        self._completion_status: TaskStatus | None = None
        self._progress: Callable[[int, int | None, str], None] | None = None
        self._done = False
        self._thread.finished.connect(self._on_drained)

    def start(self) -> None:
        if self._task is None or self._done or self._thread.isRunning():
            raise RuntimeError("The background handle cannot be started again.")
        self._worker = BackgroundTaskWorker(self._task, self._cancel_event, self._completion, self._progress)
        self._worker.moveToThread(self._thread)
        self._thread.started.connect(self._worker.run)
        self._thread.finished.connect(self._worker.deleteLater)
        self._thread.start()

    def cancel(self) -> None:
        """Suppress delivery and ask cooperative work to stop at its next checkpoint."""
        self._active = False
        self._cancel_event.set()

    def is_running(self) -> bool:
        return not self._done and self._thread.isRunning()

    def wait(self, timeout_ms: int = 5000) -> bool:
        # A scoped shutdown must not pump unrelated publications or idle callbacks.
        return not self.is_running() or self._thread.wait(max(timeout_ms, 0))

    def _reject(self, message: str) -> None:
        self._completion.value = _Completion(TaskStatus.FAILED, error=message)
        self._on_drained()

    def _on_drained(self) -> None:
        if self._done:
            return
        self._done = True
        outcome, self._completion.value = self._completion.value, None
        self._task = None
        self._progress = None
        if not self._active or self._cancel_event.is_set():
            outcome = _Completion(TaskStatus.CANCELLED)
        if outcome is None:
            outcome = _Completion(TaskStatus.FAILED, error="The background worker stopped without a result.")
        self._completion_status = outcome.status
        try:
            if outcome.status is TaskStatus.SUCCEEDED:
                self.finished.emit(outcome.result)
            elif outcome.status is TaskStatus.FAILED:
                self.failed.emit(outcome.error, outcome.details)
        finally:
            self.drained.emit()


class BackgroundTaskLane:
    """Qt adapter for Scientific Core's manual steps. No second worker or queue."""

    def __init__(self) -> None:
        self._tasks = TaskManager()
        self._running: str | None = None
        self._handles: dict[str, BackgroundTaskHandle] = {}
        self._ids: dict[BackgroundTaskHandle, str] = {}
        self._idle_actions: deque[Callable[[], None]] = deque()
        self._dispatching = False

    def when_idle(self, action: Callable[[], None]) -> None:
        self._idle_actions.append(action)
        self._start_next()

    def submit(
        self, handle: BackgroundTaskHandle, *, label: str = "Background operation",
        after: BackgroundTaskHandle | None = None,
    ) -> None:
        if handle in self._ids:
            raise ValueError("The background handle is already submitted.")
        try:
            predecessor = self._ids.get(after) if after is not None else None
            if after is not None and predecessor is None:
                raise ValueError("The preceding background task is no longer available.")
            task_id = self._tasks.submit(label, dependencies=(predecessor,) if predecessor is not None else ())
        except (RuntimeError, ValueError) as exc:
            handle.drained.connect(handle.deleteLater)
            handle._reject(str(exc))
            return
        self._handles[task_id] = handle
        self._ids[handle] = task_id
        # Keep worker progress independent of Qt; a status view reads latest snapshots.
        tasks = self._tasks
        handle._progress = lambda done, total, message: tasks.report_progress(task_id, done, total, message)
        handle.drained.connect(lambda: self._retire(task_id, handle))
        if handle._cancel_event.is_set():
            self.cancel(handle)
            return
        if self._tasks.snapshot(task_id).status is TaskStatus.BLOCKED:
            handle._reject("The preceding background task did not succeed.")
            return
        self._start_next()

    def snapshot(self, handle: BackgroundTaskHandle) -> TaskSnapshot | None:
        task_id = self._ids.get(handle)
        return self._tasks.snapshot(task_id) if task_id is not None else None

    def snapshots(self) -> tuple[TaskSnapshot, ...]:
        return self._tasks.snapshots()

    def cancel(self, handle: BackgroundTaskHandle) -> None:
        handle.cancel()
        task_id = self._ids.get(handle)
        if task_id is None:
            return
        status = self._tasks.cancel(task_id)
        if status in {TaskStatus.CANCELLED, TaskStatus.BLOCKED} and task_id != self._running:
            handle._on_drained()

    def _start_next(self) -> None:
        if self._dispatching:
            return
        self._dispatching = True
        try:
            while True:
                # Retire blocked dependents before bounded history can evict
                # them, even if an unrelated worker still owns the slot.
                blocked = {item.id for item in self._tasks.snapshots() if item.status is TaskStatus.BLOCKED}
                for task_id, handle in tuple(self._handles.items()):
                    if task_id in blocked and task_id in self._handles:
                        handle._reject("The preceding background task did not succeed.")
                if self._running is not None:
                    break
                task_id = self._tasks.take_next()
                if task_id is not None:
                    self._running = task_id
                    handle = self._handles[task_id]
                    try:
                        handle.start()
                    except (RuntimeError, ValueError) as exc:
                        handle._reject(str(exc))
                elif not self._handles and self._idle_actions:
                    self._idle_actions.popleft()()
                else:
                    break
        finally:
            self._dispatching = False

    def _retire(self, task_id: str, handle: BackgroundTaskHandle) -> None:
        if task_id == self._running:
            self._tasks.finish(task_id, handle._completion_status or TaskStatus.FAILED)
            self._running = None
        self._handles.pop(task_id, None)
        self._ids.pop(handle, None)
        handle.deleteLater()
        self._start_next()
