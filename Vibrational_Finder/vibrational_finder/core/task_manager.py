"""Bounded task state for an owner-managed, single-worker execution lane."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from threading import Lock
from uuid import uuid4


class TaskStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    CANCELLING = "cancelling"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    BLOCKED = "blocked"


_FINISH_STATUSES = frozenset((TaskStatus.SUCCEEDED, TaskStatus.FAILED, TaskStatus.CANCELLED))
_DEPENDENCY_FAILURES = frozenset((TaskStatus.FAILED, TaskStatus.CANCELLED, TaskStatus.BLOCKED))
_MAX_LABEL_LENGTH = 256
_MAX_MESSAGE_LENGTH = 512
_MAX_PROGRESS_COUNT = (1 << 63) - 1


@dataclass(frozen=True, slots=True)
class TaskProgress:
    completed: int = 0
    total: int | None = None
    message: str = ""


@dataclass(frozen=True, slots=True)
class TaskSnapshot:
    id: str
    label: str
    status: TaskStatus
    dependencies: tuple[str, ...]
    progress: TaskProgress = TaskProgress()


class TaskManager:
    """Single QThread owner; Core owns the task graph, not another worker pool.

    Finder keeps labels, step progress, and a bounded terminal history.
    Cancelling a running thread only requests a stop. Its Core step stays
    live until the owner observes the thread drain.
    """

    def __init__(self, *, max_pending: int = 16, max_history: int = 32) -> None:
        if not isinstance(max_pending, int) or max_pending < 1:
            raise ValueError("max_pending must be a positive integer")
        if not isinstance(max_history, int) or max_history < 1:
            raise ValueError("max_history must be a positive integer")
        from vibrational_finder.core.scientific_core_runtime import require_scientific_core
        require_scientific_core()
        from scientific_core.tasks import TaskManager as CoreTasks

        self._core = CoreTasks(max_active=1)
        self._max_pending = max_pending
        self._max_history = max_history
        self._tasks: dict[str, TaskSnapshot] = {}
        self._history: dict[str, None] = {}
        self._active: str | None = None
        self._lock = Lock()

    def core_task(self, task_id: str):
        """Return the immutable SDK status of a retained step."""
        with self._lock:
            if task_id not in self._tasks:
                raise KeyError(task_id)
            return self._core.get(task_id)

    def submit(self, label: str, *, dependencies: tuple[str, ...] = ()) -> str:
        with self._lock:
            ids = tuple(dict.fromkeys(dependencies))
            states = [self._tasks[key].status for key in ids]
            blocked = any(state in _DEPENDENCY_FAILURES for state in states)
            pending = len(self._tasks) - len(self._history) - int(self._active is not None)
            if not blocked and pending >= self._max_pending:
                raise RuntimeError("background task queue is full")
            task_id = uuid4().hex
            self._core.add(task_id, ids)
            self._tasks[task_id] = TaskSnapshot(task_id, label[:_MAX_LABEL_LENGTH], TaskStatus.QUEUED, ids)
            if blocked:
                self._complete(task_id, TaskStatus.BLOCKED)
            return task_id

    def take_next(self) -> str | None:
        with self._lock:
            if self._active is not None:
                return None
            from scientific_core.tasks import Status

            for task in self._core.history():
                if task.status is not Status.PENDING:
                    continue
                if any(self._core.get(dep).status is not Status.SUCCEEDED for dep in task.dependencies):
                    continue
                running = self._core.start(task.task_id)
                self._active = task.task_id
                self._tasks[task.task_id] = replace(self._tasks[task.task_id], status=TaskStatus(running.status.value))
                return task.task_id
            return None

    def cancel(self, task_id: str) -> TaskStatus:
        with self._lock:
            task = self._tasks[task_id]
            if task.status is TaskStatus.QUEUED:
                return self._complete(task_id, TaskStatus.CANCELLED)
            if task.status is TaskStatus.RUNNING:
                self._tasks[task_id] = replace(task, status=TaskStatus.CANCELLING)
                return TaskStatus.CANCELLING
            return task.status

    def finish(self, task_id: str, status: TaskStatus) -> TaskStatus:
        status = TaskStatus(status)
        if status not in _FINISH_STATUSES:
            raise ValueError("finish requires succeeded, failed, or cancelled")
        with self._lock:
            task = self._tasks[task_id]
            if self._active != task_id:
                raise ValueError("only the active task can finish")
            if task.status is TaskStatus.CANCELLING:
                status = TaskStatus.CANCELLED
            self._active = None
            return self._complete(task_id, status)

    def report_progress(
        self, task_id: str, completed: int, total: int | None = None, message: str = ""
    ) -> None:
        """Keep only the latest bounded progress for the live, uncancelled worker."""
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None or task.status is not TaskStatus.RUNNING:
                return
            if total is not None:
                total = max(0, min(int(total), _MAX_PROGRESS_COUNT))
            limit = total if total is not None else _MAX_PROGRESS_COUNT
            completed = max(0, min(int(completed), limit))
            if total:
                # A new processing stage may restart its own step counter.
                previous = self._core.get(task_id).progress
                self._core.report(task_id, max(previous, completed / total))
            progress = TaskProgress(completed, total, message[:_MAX_MESSAGE_LENGTH])
            self._tasks[task_id] = replace(task, progress=progress)

    def snapshot(self, task_id: str) -> TaskSnapshot:
        """Return an immutable snapshot; unknown or evicted IDs raise KeyError."""
        with self._lock:
            return self._tasks[task_id]

    def snapshots(self) -> tuple[TaskSnapshot, ...]:
        """Return retained snapshots in submission order."""
        with self._lock:
            return tuple(self._tasks.values())

    def _complete(self, task_id: str, status: TaskStatus) -> TaskStatus:
        if status in {TaskStatus.CANCELLED, TaskStatus.BLOCKED}:
            self._core.cancel(task_id)
        else:
            outcome = self._core.finish(task_id, error="failed" if status is TaskStatus.FAILED else None)
            status = TaskStatus(outcome.status.value)
        self._mark_terminal(task_id, status)
        if status is not TaskStatus.SUCCEEDED:
            from scientific_core.tasks import Status

            # Dependencies always precede their dependents, so one pass suffices.
            unavailable = {task_id}
            for step in self._core.history():
                if step.status is Status.PENDING and not unavailable.isdisjoint(step.dependencies):
                    self._core.cancel(step.task_id)
                    self._mark_terminal(step.task_id, TaskStatus.BLOCKED)
                    unavailable.add(step.task_id)
        self._trim_history()
        return status

    def _mark_terminal(self, task_id: str, status: TaskStatus) -> None:
        self._tasks[task_id] = replace(self._tasks[task_id], status=status)
        self._history[task_id] = None

    def _trim_history(self) -> None:
        while len(self._history) > self._max_history:
            oldest = next(iter(self._history))
            del self._history[oldest]
            del self._tasks[oldest]

        # The SDK keeps history for the lifetime of a manager. Compact in
        # batches; manual steps have no callable, thread or result to migrate.
        if len(self._core.history()) <= 2 * (self._max_pending + self._max_history):
            return
        history = self._core.history()
        settled = (replace(t, dependencies=tuple(k for k in t.dependencies if k in self._history))
                   for t in history if t.task_id in self._history)
        compact = self._core.from_history(settled, max_active=1)
        for task in history:
            key = task.task_id
            if key in self._tasks and key not in self._history:
                compact.add(key, (k for k in task.dependencies if k in self._tasks))
                if key == self._active:
                    compact.start(key)
                    compact.report(key, task.progress)
        self._core = compact
