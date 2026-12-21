"""A scoped action may schedule approved methods on its visible artifacts."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import TYPE_CHECKING, Protocol

from .artifacts import ScientificArtifact
from .background import MethodRef
from .common import ArtifactRef, ComputeContext, Parameters, freeze_parameters
from .workflow import MethodDescriptor, PipelineMethodInfo as PipelineMethodInfo

if TYPE_CHECKING:
    from .ui import ActionRequest, ActionResult


RUNTIME_INVOKE = "runtime.invoke"


@dataclass(frozen=True, slots=True)
class InvocationRequest:
    """An exact runtime method and referenced artifacts for its named inputs."""

    slot: str
    method: MethodRef
    inputs: Mapping[str, ArtifactRef]
    parameters: Parameters = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "inputs", MappingProxyType(dict(self.inputs)))
        object.__setattr__(self, "parameters", freeze_parameters(self.parameters))


@dataclass(frozen=True, slots=True)
class InvocationTicket:
    """An opaque identifier correlating a request and its continuation."""

    id: str


class InvocationStatus(str, Enum):
    REQUESTED = "requested"
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True)
class InvocationResult:
    """Validated, detached outputs; this does not add them to the project."""

    ticket: InvocationTicket
    outputs: Mapping[str, ScientificArtifact]

    def __post_init__(self) -> None:
        object.__setattr__(self, "outputs", MappingProxyType(dict(self.outputs)))


class InvocationContinuation(Protocol):
    """Optional per-ticket callback in place of the action's default resume."""

    def __call__(
        self, request: ActionRequest, result: InvocationResult, context: ComputeContext,
    ) -> ActionResult: ...


class RuntimeInvoke(Protocol):
    """Discover eligible methods and queue at most one request per callback.

    The host supplies this capability only for the current action callback.
    Calling `invoke` returns a ticket immediately; the host runs the method
    and delivers a validated result through the handler's continuation.
    """

    def discover(self, slot: str | None = None) -> tuple[MethodDescriptor, ...]: ...

    def catalog(self, slot: str | None = None) -> dict[str, object]:
        """Return detached JSON-compatible descriptions of methods and their port schemas."""
        ...

    def invoke(self, request: InvocationRequest) -> InvocationTicket: ...

    def status(self, ticket: InvocationTicket) -> InvocationStatus: ...

    def result(self, ticket: InvocationTicket) -> InvocationResult | None:
        """Return a finished result or None immediately; never wait."""
        ...

    def cancel(self, ticket: InvocationTicket) -> bool:
        """Withdraw this callback's request before it is handed to the queue."""
        ...

    def subscribe(self, ticket: InvocationTicket, callback: InvocationContinuation) -> None:
        """Replace the default resume callback for this request's successful completion."""
        ...
