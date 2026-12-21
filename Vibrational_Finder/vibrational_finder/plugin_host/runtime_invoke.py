"""Collect and execute bounded, detached scientific calls for one action run."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from uuid import uuid4

from vibrational_finder.cancellation import JobCancelled, checkpoint
from vibrational_finder.plugin_api.artifacts import (
    MAX_SCIENTIFIC_ARTIFACTS, ScientificArtifact, _check_ref,
)
from vibrational_finder.plugin_api.background import MethodRef
from vibrational_finder.plugin_api.common import ArtifactRef, Parameters
from vibrational_finder.plugin_api.runtime import (
    InvocationContinuation, InvocationRequest, InvocationResult, InvocationStatus, InvocationTicket, RuntimeInvoke,
)
from vibrational_finder.plugin_api.workflow import MethodDescriptor
from vibrational_finder.plugin_host.method_catalog import build_method_catalog
from vibrational_finder.plugin_host.scientific_executor import (
    MethodSpec, ScientificStepExecutor, method_parameters, method_ports,
)


MAX_INVOCATIONS = 8
_current_stage: ContextVar[InvocationCollector | None] = ContextVar("invocation_stage", default=None)


@dataclass(frozen=True, slots=True)
class PendingInvocation:
    ticket: InvocationTicket
    slot: str
    method: MethodRef
    inputs: Mapping[str, ScientificArtifact]
    parameters: Parameters
    _spec: MethodSpec = field(repr=False)
    continuation: InvocationContinuation | None = field(default=None, repr=False, compare=False)


class _StageRuntime:
    """Plugin-facing facade; no pending work or saved payloads in the public API."""

    __slots__ = ("_stage",)

    def __init__(self, stage: InvocationCollector) -> None:
        self._stage: InvocationCollector | None = stage

    def _active_stage(self) -> InvocationCollector:
        stage = self._stage
        if stage is None or _current_stage.get() is not stage:
            raise ValueError("The invocation service is only available during its action stage.")
        stage._session.require_current()
        return stage

    def discover(self, slot: str | None = None) -> tuple[MethodDescriptor, ...]:
        stage = self._active_stage()
        if slot is not None and type(slot) is not str:
            raise ValueError("A scientific method slot must be text.")
        available = stage._session._executor.available_methods()
        return tuple(info for info in available if slot is None or info.slot == slot)

    def catalog(self, slot: str | None = None) -> dict[str, object]:
        return build_method_catalog(self.discover(slot))

    def invoke(self, request: InvocationRequest) -> InvocationTicket:
        stage = self._active_stage()
        if stage.pending is not None:
            raise ValueError("An action stage can request only one scientific invocation.")
        pending = stage._session._prepare(request)
        stage._pending = pending
        return pending.ticket

    def status(self, ticket: InvocationTicket) -> InvocationStatus:
        return self._active_stage()._session._status(ticket)

    def result(self, ticket: InvocationTicket) -> InvocationResult | None:
        session = self._active_stage()._session
        session._status(ticket)
        return session._results.get(ticket)

    def cancel(self, ticket: InvocationTicket) -> bool:
        stage = self._active_stage()
        status = stage._session._status(ticket)
        if status is not InvocationStatus.REQUESTED or stage.pending is None or stage.pending.ticket != ticket:
            return False
        stage._pending = None
        stage._session._statuses[ticket] = InvocationStatus.CANCELLED
        return True

    def subscribe(self, ticket: InvocationTicket, callback: InvocationContinuation) -> None:
        stage = self._active_stage()
        status = stage._session._status(ticket)
        pending = stage.pending
        if status is not InvocationStatus.REQUESTED or pending is None or pending.ticket != ticket:
            raise ValueError("Subscribe to a request from the current callback before it goes to the queue.")
        if pending.continuation is not None or not callable(callback):
            raise ValueError("This invocation requires one callable completion subscriber.")
        stage._pending = replace(pending, continuation=callback)


class InvocationCollector:
    """Host handle for a stage; pass only its runtime facade to the action."""

    __slots__ = ("_session", "_runtime", "_pending")

    def __init__(self, session: InvocationSession) -> None:
        self._session = session
        self._runtime = _StageRuntime(self)
        self._pending: PendingInvocation | None = None

    @property
    def runtime(self) -> RuntimeInvoke:
        return self._runtime

    @property
    def pending(self) -> PendingInvocation | None:
        return self._pending


class InvocationSession:
    """Orchestrate one action on an owner-managed, sequential execution lane.

    The host collects an action stage, queues any pending call separately,
    and gives its result to the next stage. Nothing is written to a project.
    """

    def __init__(
        self, executor: ScientificStepExecutor, artifacts: tuple[ScientificArtifact, ...],
        require_current: Callable[[], None],
    ) -> None:
        if (type(artifacts) is not tuple or len(artifacts) > MAX_SCIENTIFIC_ARTIFACTS
                or any(type(item) is not ScientificArtifact for item in artifacts)):
            raise ValueError("An invocation session needs a bounded snapshot of saved scientific artifacts.")
        self._ids = {item.ref.id for item in artifacts}
        if len(self._ids) != len(artifacts):
            raise ValueError("Saved scientific artifact IDs must be unique.")
        self._executor = executor
        self._guard = require_current
        self._index = {item.ref: item for item in artifacts}
        self._used: dict[tuple[str, MethodRef], MethodSpec] = {}
        self._statuses: dict[InvocationTicket, InvocationStatus] = {}
        self._results: dict[InvocationTicket, InvocationResult] = {}
        self._collecting = False
        self._executing = False
        self._pending: PendingInvocation | None = None

    def _require_target(self, slot: str, method: MethodRef, spec: MethodSpec) -> None:
        if self._executor.resolve(slot, method) != spec:
            raise ValueError("The selected scientific method changed during the action.")

    def require_current(self) -> None:
        """Check action scope, cancellation and all targets used by this run."""
        checkpoint()
        self._guard()
        for (slot, method), spec in self._used.items():
            self._require_target(slot, method, spec)
        checkpoint()

    @contextmanager
    def collect(self) -> Iterator[InvocationCollector]:
        if (self._collecting or self._executing or self._pending is not None
                or _current_stage.get() is not None):
            raise ValueError("Complete the current invocation stage before collecting another.")
        self._collecting = True
        try:
            self.require_current()
            collector = InvocationCollector(self)
            token = _current_stage.set(collector)
            try:
                try:
                    yield collector
                finally:
                    _current_stage.reset(token)
                    collector._runtime._stage = None
                self.require_current()
                pending = collector.pending
                if pending is not None:
                    self._require_target(pending.slot, pending.method, pending._spec)
                checkpoint()
                self._pending = pending
            except BaseException:
                collector._pending = None
                raise
        finally:
            self._collecting = False

    def _prepare(self, request: InvocationRequest) -> PendingInvocation:
        if len(self._statuses) >= MAX_INVOCATIONS:
            raise ValueError(f"An action can request at most {MAX_INVOCATIONS} scientific invocations.")
        if type(request) is not InvocationRequest or type(request.slot) is not str:
            raise ValueError("A scientific invocation requires a typed request.")
        spec = self._executor.resolve(request.slot, request.method)
        ports, _ = method_ports(spec)
        if any(type(name) is not str for name in request.inputs) or request.inputs.keys() != ports.keys():
            raise ValueError("Bind exactly one saved or previously invoked result to each input port.")
        bound = {}
        for name, kind in ports.items():
            ref = request.inputs[name]
            _check_ref(ref)
            if ref.kind != kind:
                raise ValueError(f"The result for {name} does not match the declared {kind} input.")
            if ref not in self._index:
                raise ValueError(f"The result for {name} is not available in this action run.")
            bound[name] = self._index[ref]
        parameters = method_parameters(spec, request.parameters)
        checkpoint()
        ticket = InvocationTicket(uuid4().hex)
        self._statuses[ticket] = InvocationStatus.REQUESTED
        return PendingInvocation(ticket, request.slot, request.method, MappingProxyType(bound), parameters, spec)

    def _status(self, ticket: InvocationTicket) -> InvocationStatus:
        if type(ticket) is not InvocationTicket or type(ticket.id) is not str or ticket not in self._statuses:
            raise ValueError("This invocation ticket does not belong to the current action run.")
        return self._statuses[ticket]

    def mark_queued(self, pending: PendingInvocation) -> None:
        """Owner-thread handoff before registration in the task lane."""
        if pending is not self._pending or self._status(pending.ticket) is not InvocationStatus.REQUESTED:
            raise ValueError("This scientific invocation is not available to queue.")
        self._statuses[pending.ticket] = InvocationStatus.QUEUED

    def execute(self, pending: PendingInvocation) -> InvocationResult:
        """Run the exact queued call once, without starting or queuing any work."""
        if (self._collecting or self._executing or pending is None
                or pending is not self._pending or _current_stage.get() is not None
                or self._status(pending.ticket) is not InvocationStatus.QUEUED):
            raise ValueError("This scientific invocation is not pending in the current action run.")
        self._pending = None
        self._executing = True
        try:
            self.require_current()
            self._require_target(pending.slot, pending.method, pending._spec)
            self._statuses[pending.ticket] = InvocationStatus.RUNNING
            artifacts = self._executor.execute(
                pending.slot, pending.method, pending.inputs, pending.parameters,
                artifact_index=MappingProxyType(self._index),
            )
            self.require_current()
            self._require_target(pending.slot, pending.method, pending._spec)
            _, expected = method_ports(pending._spec)
            if any(type(item) is not ScientificArtifact or item.method != pending.method for item in artifacts):
                raise ValueError("The invocation did not return artifacts from the selected method.")
            outputs = {item.output_name or "output": item for item in artifacts}
            new_ids = {item.ref.id for item in artifacts}
            if (len(outputs) != len(artifacts) or len(new_ids) != len(artifacts)
                    or not self._ids.isdisjoint(new_ids)
                    or {name: item.ref.kind for name, item in outputs.items()} != expected):
                raise ValueError("The invocation returned invalid output ports or artifact IDs.")
            result = InvocationResult(pending.ticket, outputs)
            checkpoint()
            self._used[pending.slot, pending.method] = pending._spec
            self._index.update((item.ref, item) for item in artifacts)
            self._ids.update(new_ids)
            self._results[pending.ticket] = result
            self._statuses[pending.ticket] = InvocationStatus.SUCCEEDED
            return result
        except JobCancelled:
            self._statuses[pending.ticket] = InvocationStatus.CANCELLED
            raise
        except BaseException:
            self._statuses[pending.ticket] = InvocationStatus.FAILED
            raise
        finally:
            self._executing = False
