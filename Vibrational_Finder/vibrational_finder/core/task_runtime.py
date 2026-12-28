"""Share Scientific Core's machine budget between Finder jobs and interactive views."""

from collections.abc import Callable, Sequence
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import replace
from functools import cache
from contextlib import nullcontext
import os
import sys
from threading import Event
from typing import TypeVar

from vibrational_finder.cancellation import (
    JobCancelled, checkpoint, current_cancel_event, current_runtime_checkpoint, current_task_progress,
)
from vibrational_finder.core.scientific_core_runtime import require_scientific_core
from vibrational_finder.core.power_profile import batch_slots


_T = TypeVar("_T")
_Input = TypeVar("_Input")
_owner = ContextVar("raman_core_owner", default=None)
# Match the existing volume reader's budget for staging, decoding and freezing an ROI.
_WORKING_BYTES = 64 << 20

# A single-threaded Windows CPython worker also starts three service threads.
# These slots belong to this particular executable, not to in-process tasks.
PYTHON_WORKER_SLOTS = 4 if os.name == "nt" else 1


def run_python_worker(ctx, args, **options):
    """Supervise the actual interpreter, keeping one numerical thread per reader."""
    executable = sys.executable
    if os.name == "nt":
        env = os.environ.copy()
        base = getattr(sys, "_base_executable", None)
        if base and base != executable:
            # The Windows venv launcher would hide its child from Core's thread probe.
            env["__PYVENV_LAUNCHER__"] = executable
            executable = base
        for key in ("OMP_NUM_THREADS", "OMP_THREAD_LIMIT", "OPENBLAS_NUM_THREADS", "BLIS_NUM_THREADS",
                    "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "NUMEXPR_MAX_THREADS", "VECLIB_MAXIMUM_THREADS"):
            env[key] = "1"
        options["env"] = env
    return ctx.run_external([executable, *args], **options)


@cache
def resource_host():
    """Keep local CPU and memory accounting shared, including with AMCR via MachineBudget."""
    require_scientific_core()
    from scientific_core.resources import MachineBudget, ResourceHost

    machine = MachineBudget.default()
    limits = replace(machine.limits, files=32)  # Local file leases for instrument recordings.
    try:
        cap = int(os.environ.get("RAMAN_MAX_WORKERS", "0"))
    except ValueError:
        cap = 0
    if cap > 0:
        limits = replace(limits, slots=min(limits.slots, cap))
    return ResourceHost.local(limits, machine=machine)


def _active_owner():
    owner = _owner.get()
    if owner is None:
        return None
    from scientific_core.runtime.context import current_execution

    # Only the root invocation can suspend and lend its CPU grant.
    return owner if current_execution() is owner else None


def wait_for_io(ready: Event, timeout: float) -> bool:
    """Release the CPU while a child process produces its response."""
    owner = _active_owner()
    if owner is None:
        return ready.wait(timeout)
    return owner.wait_for(ready, timeout=timeout)


def drive_queue(drive: Callable[[], _T], stop: Event, *, on_poll=None) -> _T:
    """Lend the grant while a Core queue is driven outside a managed worker."""
    owner = _active_owner()
    if owner is None:
        return drive()
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="raman-queue") as coordinator:
        future = coordinator.submit(drive)
        try:
            while not future.done():
                checkpoint()
                owner.wait_for(future, timeout=.05)
                if on_poll is not None:
                    on_poll()
            return future.result()
        finally:
            stop.set()


def run_core_task(
    operation: Callable[[], _T], *, is_current: Callable[[], bool] | None = None,
    memory_bytes: int = _WORKING_BYTES,
) -> _T:
    """Keep the caller's thread and publish only after cancellation checks."""
    checkpoint()
    require_scientific_core()
    from scientific_core.runtime.context import ExecutionContext, current_execution
    from scientific_core.resources import Resources
    from scientific_core.sdk import Application

    event = current_cancel_event.get()
    progress = current_task_progress.get()

    def cancelled() -> bool:
        return (event is not None and event.is_set()) or (is_current is not None and not is_current())

    def execute(context: ExecutionContext) -> _T:
        owner_token = _owner.set(context if parent is None else None)
        # Core isolates child contexts. Carry only the Finder task controls.
        cancel_token = current_cancel_event.set(event)
        progress_token = current_task_progress.set(progress)
        # Use the *active* Core context, including one created inside a method,
        # so existing Finder checkpoints also observe inherited Core controls.
        token = current_runtime_checkpoint.set(lambda: current_execution().checkpoint())
        try:
            checkpoint()
            result = operation()
            checkpoint()
            return result
        finally:
            current_runtime_checkpoint.reset(token)
            current_task_progress.reset(progress_token)
            current_cancel_event.reset(cancel_token)
            _owner.reset(owner_token)

    try:
        parent = current_execution()
    except RuntimeError:
        parent = None

    try:
        if parent is not None:
            if is_current is None:
                if parent is _owner.get():
                    # Preserve the root's ability to lend its CPU grant during a wait.
                    result = operation()
                    checkpoint()
                    return result
                return parent.run_child(execute, slots=1)
            context = ExecutionContext(cancelled=cancelled, parent=parent, slots=1)
            with context.activate():
                return execute(context)

        with Application() as app:
            group = app.resources(resource_host())
            request = Resources(slots=1, memory_bytes=min(group.limits.memory_bytes, memory_bytes))
            return group.run(execute, request=request, cancelled=cancelled, admission_timeout=5.0)
    except CancelledError as exc:
        raise JobCancelled() from exc


def _span(calculate, items, indices):
    values = []
    for i in indices:
        checkpoint()
        values.append(calculate(items[i]))
    return values


def map_blocks(calculate: Callable[[_Input], _T], items: Sequence[_Input], *,
               block_size: int = 1, memory_bytes: int = _WORKING_BYTES) -> list[_T]:
    """Release the machine grant between spans. Never reacquire a parent's slots."""
    require_scientific_core()
    from scientific_core.resources import Resources
    from scientific_core.runtime.context import current_execution
    from scientific_core.sdk import Application

    checkpoint()
    try:
        current_execution()
    except RuntimeError:
        pass
    else:
        return _span(calculate, items, range(len(items)))
    if not len(items):
        return []
    event = current_cancel_event.get()
    output = []

    def compute(ctx, first, stop):
        # Nested work reuses the active grant, as in run_core_task.
        token = _owner.set(ctx)
        control = current_runtime_checkpoint.set(ctx.checkpoint)
        try:
            return _span(calculate, items, range(first, stop))
        finally:
            current_runtime_checkpoint.reset(control)
            _owner.reset(token)

    try:
        with Application() as app:
            group = app.resources(resource_host())
            group.run_blocks(len(items), compute, lambda first, stop, rows: output.extend(rows),
                             request=Resources(1, memory_bytes), block_size=block_size,
                             max_items=block_size, admission_timeout=5.,
                             cancelled=event.is_set if event is not None else None)
    except CancelledError as exc:
        raise JobCancelled() from exc
    return output


def calculation_slots(memory_bytes: int, *, external: bool = False) -> int:
    """Snapshot for batch sizing. Core still admits every task independently."""
    host = resource_host()
    slots = host.limits.slots
    usage = None
    available = host.limits.memory_bytes - host.usage().used.memory_bytes
    if host.machine is not None and slots > 1:
        # A long serial job has no queue admissions to refresh Core's load sample.
        if os.name == "nt":
            hint = getattr(host.machine, "refresh_hint", None)
            if hint is not None:
                usage = hint()
            else:
                # Compatibility with bundled Core wheels through 0.2.1b8.
                from scientific_core.resources import ResourceBusy
                try:
                    usage = host.machine.refresh()
                except ResourceBusy as exc:
                    if exc.resource != "machine_busy":
                        raise
            if usage is None:
                return 0
        else:
            usage = host.machine.refresh()
        available = min(available, host.machine.limits.memory_bytes - usage.used.memory_bytes)
    slots = batch_slots(slots, usage)
    if external:
        slots //= PYTHON_WORKER_SLOTS
    # wait_for lends the owner's CPU grant, but its working memory stays reserved.
    return max(0, min(slots, (available - 32) // max(1, memory_bytes)))


def map_calculations(
    calculate: Callable[[_Input], _T], items: Sequence[_Input], *, block_size: int, memory_bytes: int, external=False, on_poll=None,
) -> list[_T]:
    """Score independent, read-only inputs. Only the owner consumes results, in input order."""
    checkpoint()

    owner = _active_owner()
    # External jobs reserve their own threads via ExecutionContext.run_external.
    # A caller without spare grants uses the ordinary in-process reader.
    if external and (owner is None or len(items) <= block_size):
        return []
    if len(items) <= block_size:
        return _span(calculate, items, range(len(items)))
    if owner is None:
        return map_blocks(calculate, items, block_size=block_size, memory_bytes=memory_bytes)
    host = resource_host()
    slots = calculation_slots(memory_bytes, external=external)
    worker_slots = PYTHON_WORKER_SLOTS if external else 1
    if slots < 2:
        return [] if external else _span(calculate, items, range(len(items)))

    from scientific_core.sdk import Application
    from scientific_core.tasks import Status

    # Keep the number of receipts bounded even for a very large CLI library.
    capacity = min(32, slots * 2)
    step = max(block_size, (len(items) + capacity - 1) // capacity)
    blocks = [range(i, min(i + step, len(items))) for i in range(0, len(items), step)]
    completed: dict[int, list[_T]] = {}
    errors: dict[int, Exception] = {}
    stop, wake = Event(), Event()

    def job(index):
        def score(ctx):
            token = current_cancel_event.set(stop)
            runtime = current_runtime_checkpoint.set(ctx.checkpoint)
            try:
                with nullcontext() if external else ctx.reserve_threads(1):
                    completed[index] = _span(calculate, items, blocks[index])
                return b""  # The stream retains only the receipt, never a spectrum.
            except Exception as exc:
                errors[index] = exc
                raise
            finally:
                current_runtime_checkpoint.reset(runtime)
                current_cancel_event.reset(token)
                wake.set()
        return score

    def drive():
        # A managed worker cannot poll its own queue. This thread only drives
        # admission and completion. Core owns all numerical worker threads.
        with Application() as app:
            group = app.resources(host)
            plan = group.plan_batch((len(b) for b in blocks), max_workers=slots, slots=worker_slots,
                                    memory_bytes=memory_bytes)
            stream = group.task_stream(capacity=len(blocks), batch_size=1, receipt_bytes=1, limits=plan.limits)
            try:
                stream.submit_many((job(i) for i in range(len(blocks))), seal=True, slots=worker_slots,
                                   min_slots=worker_slots, memory_bytes=memory_bytes)
                while not stream.done:
                    if stop.is_set():
                        raise JobCancelled()
                    batch = stream.poll()
                    if not batch:
                        wake.wait(.005 if stream.resources().active_tasks else .025)
                        wake.clear()
                        continue
                    for entry in batch:
                        if entry.status is not Status.SUCCEEDED:
                            raise errors.get(entry.index, RuntimeError(entry.error))
                    stream.acknowledge(batch)
            finally:
                stop.set()
                stream.close()

    drive_queue(drive, stop, on_poll=on_poll)
    checkpoint()
    return [result for i in range(len(blocks)) for result in completed[i]]
