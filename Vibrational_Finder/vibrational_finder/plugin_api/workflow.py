"""Declarative pipelines; this module neither resolves nor executes methods."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from .background import MethodRef, ParameterSpec
from .common import ArtifactRef, Parameters, freeze_parameters


PIPELINE_SLOT = "workflow.pipeline"
MethodRuntime = Literal["native", "process", "trusted_python"]


@dataclass(frozen=True, slots=True)
class PipelinePort:
    name: str
    artifact_kind: str


@dataclass(frozen=True, slots=True)
class PipelineMethodInfo:
    """A host-discovered method; descriptive metadata grants no access.

    Numeric provider declarations do not describe host settings or form a
    complete schema. None means this route exposes no provider metadata;
    an empty tuple means the provider has no declared numeric controls.
    The host treats an omitted optional provider declaration as empty.
    """

    slot: str
    method: MethodRef
    label: str
    inputs: tuple[PipelinePort, ...]
    outputs: tuple[PipelinePort, ...]
    default_parameters: Parameters
    runtime_id: MethodRuntime | None = field(default=None, kw_only=True, compare=False)
    provider_parameter_specs: tuple[ParameterSpec, ...] | None = field(default=None, kw_only=True, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "default_parameters", freeze_parameters(self.default_parameters))
        if self.provider_parameter_specs is not None:
            object.__setattr__(self, "provider_parameter_specs", tuple(self.provider_parameter_specs))


# Public discovery name; keep the existing class, imports and six arguments.
MethodDescriptor = PipelineMethodInfo


@dataclass(frozen=True, slots=True)
class PipelineInput:
    """A named entry point of a pipeline, bound by the caller at execution."""

    name: str


@dataclass(frozen=True, slots=True)
class StepOutput:
    """A named output of an earlier pipeline step."""

    step_id: str
    name: str


@dataclass(frozen=True, slots=True)
class PipelineBinding:
    name: str  # destination port
    source: PipelineInput | StepOutput


@dataclass(frozen=True, slots=True)
class PipelineStep:
    id: str
    slot: str
    method: MethodRef
    parameters: Parameters
    inputs: tuple[PipelineBinding, ...]
    outputs: tuple[PipelinePort, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "parameters", freeze_parameters(self.parameters))


@dataclass(frozen=True, slots=True)
class PipelineDefinition:
    """Ordered steps and exported ports; the host checks kinds and bindings.

    Only earlier steps may be referenced. The host resolves exact method
    releases and validates each binding against the real slot port types
    before dispatch; a definition cannot override a slot's requirements.
    """

    id: str
    label: str
    inputs: tuple[PipelinePort, ...]
    steps: tuple[PipelineStep, ...]
    outputs: tuple[PipelineBinding, ...]


@dataclass(frozen=True, slots=True)
class ArtifactBinding:
    name: str
    artifact: ArtifactRef


@dataclass(frozen=True, slots=True)
class PipelineRunRequest:
    definition: PipelineDefinition
    inputs: tuple[ArtifactBinding, ...]


@dataclass(frozen=True, slots=True)
class PipelineRunResult:
    outputs: tuple[ArtifactBinding, ...]
    warnings: tuple[str, ...] = ()
