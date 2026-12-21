"""Cooperative cancellation and progress for the current background job."""

from collections.abc import Callable
from concurrent.futures import CancelledError
from contextvars import ContextVar
from threading import Event


class JobCancelled(Exception):
    """The job was superseded or cancelled; no result should be applied."""


current_cancel_event: ContextVar[Event | None] = ContextVar("current_cancel_event", default=None)
current_runtime_checkpoint: ContextVar[Callable[[], None] | None] = ContextVar(
    "current_runtime_checkpoint", default=None,
)
current_task_progress: ContextVar[Callable[[int, int | None, str], None] | None] = ContextVar(
    "current_task_progress", default=None,
)


def checkpoint() -> None:
    event = current_cancel_event.get()
    if event is not None and event.is_set():
        raise JobCancelled()
    runtime_checkpoint = current_runtime_checkpoint.get()
    if runtime_checkpoint is not None:
        try:
            runtime_checkpoint()
        except CancelledError as exc:
            raise JobCancelled() from exc


def report_task_progress(completed: int, total: int | None = None, message: str = "") -> None:
    """Publish optional progress without letting an observer affect the job outcome."""
    observer = current_task_progress.get()
    if observer is not None:
        try:
            observer(completed, total, message)
        except Exception:
            # Observation is best-effort; cancellation is checked separately.
            pass
