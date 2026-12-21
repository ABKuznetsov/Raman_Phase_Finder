"""Cooperative progress and cancellation for in-process, trusted providers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from vibrational_finder.cancellation import JobCancelled, current_cancel_event, report_task_progress


@dataclass(frozen=True, slots=True)
class HostComputeContext:
    progress: Callable[[int, int | None, str], None] | None = None

    def is_cancelled(self) -> bool:
        event = current_cancel_event.get()
        return event is not None and event.is_set()

    def report_progress(self, completed: int, total: int | None = None, message: str = "") -> None:
        if self.is_cancelled():
            raise JobCancelled()
        if (type(completed) is not int or completed < 0
                or (total is not None and (type(total) is not int or total < completed))
                or not isinstance(message, str) or len(message) > 512):
            raise ValueError("Invalid plugin progress update.")
        if self.progress is not None:
            self.progress(completed, total, message)
        else:
            report_task_progress(completed, total, message)
