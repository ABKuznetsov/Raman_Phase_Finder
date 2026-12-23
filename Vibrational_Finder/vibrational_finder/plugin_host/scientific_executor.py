"""Resolve and execute one scientific method without owning a project or a GUI."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.core.incremental_processing import ProcessingStep
from vibrational_finder.core.task_runtime import run_core_task
from vibrational_finder.plugin_api.analysis import GAIN_SLOT, MATCH_SLOT
from vibrational_finder.plugin_api.artifacts import (
    ScientificArtifact, SpectrumResult, _check_method, validate_artifact_parameters,
)
from vibrational_finder.plugin_api.background import MethodRef, ParameterSpec, normalize_parameters
from vibrational_finder.plugin_api.common import ArtifactRef, Parameters
from vibrational_finder.plugin_api.custom_analysis import CUSTOM_SLOT
from vibrational_finder.plugin_api.processing import TRANSFORM_SLOT
from vibrational_finder.plugin_api.workflow import MethodDescriptor, MethodRuntime, PipelinePort
from vibrational_finder.plugin_host.analysis_dispatch import AnalysisDispatcher, AnalysisMethod
from vibrational_finder.plugin_host.background_releases import BackgroundMethodSpec, BackgroundReleases
from vibrational_finder.plugin_host.custom_analysis_work import execute_custom
from vibrational_finder.plugin_host.pipeline_processing import (
    NATIVE_PROCESSING_METHODS, PROCESSING_SLOTS, ProcessingPipelineMethod, ProcessingPipelineResult, processing_method,
)
from vibrational_finder.plugin_host.pipeline_search import NATIVE_SEARCH_METHODS, SEARCH_SLOTS, SearchPipelineMethod
from vibrational_finder.plugin_host.pipeline_transform import NATIVE_NORMALIZATION, TransformPipelineMethod
from vibrational_finder.project_series import new_project_object_id


WORKER_SLOTS = frozenset((*PROCESSING_SLOTS, MATCH_SLOT, CUSTOM_SLOT))
_SLOTS = WORKER_SLOTS | SEARCH_SLOTS | {TRANSFORM_SLOT}
_TypedMethod = ProcessingPipelineMethod | SearchPipelineMethod | TransformPipelineMethod
MethodSpec = BackgroundMethodSpec | _TypedMethod


def method_ports(spec: MethodSpec) -> tuple[dict[str, str], dict[str, str]]:
    if isinstance(spec, _TypedMethod):
        return dict(spec.inputs), dict(spec.outputs)
    inputs = {port.name: port.kind for port in spec.input_ports} or {"input": spec.input_kind}
    outputs = {port.name: port.kind for port in spec.output_ports} or {"output": spec.output_kind}
    return inputs, outputs


def method_parameters(spec: MethodSpec, parameters: Parameters) -> Parameters:
    values = validate_artifact_parameters(parameters)
    normalized = (spec.normalize(values) if isinstance(spec, _TypedMethod)
                  else normalize_parameters(spec.parameters, values))
    return validate_artifact_parameters(normalized)


def _discovery_metadata(spec: MethodSpec) -> tuple[MethodRuntime, tuple[ParameterSpec, ...] | None]:
    """Describe the actual route already resolved by the host, not a policy."""
    provider: BackgroundMethodSpec | AnalysisMethod | None
    if isinstance(spec, BackgroundMethodSpec):
        provider = spec
    elif isinstance(spec, ProcessingPipelineMethod):
        provider = spec.external
    else:
        provider = spec.provider
    if isinstance(provider, BackgroundMethodSpec):
        return "process", provider.parameters
    if isinstance(provider, AnalysisMethod):
        return "trusted_python", provider.parameters
    return "native", None


def _origin(
    artifact: ScientificArtifact, index: Mapping[ArtifactRef, ScientificArtifact],
) -> tuple[str, str | None] | None:
    """Follow only an explicit measurement input, not arbitrary dependencies."""
    visited = set()
    while artifact.ref not in visited:
        if artifact.source_spectrum_id is not None:
            return artifact.source_spectrum_id, artifact.input_digest
        visited.add(artifact.ref)
        ref = artifact.input_bindings.get("spectrum")
        if ref is None or ref.kind != "spectrum" or ref not in index:
            break
        artifact = index[ref]
    return None


def _check_search_origin(
    slot: str, inputs: Mapping[str, ScientificArtifact], index: Mapping[ArtifactRef, ScientificArtifact],
) -> None:
    origin = _origin(inputs["spectrum"], index)
    evidence = _origin(inputs["bands" if slot == MATCH_SLOT else "accepted"], index)
    if origin is not None and evidence is not None and origin != evidence:
        raise ValueError("The spectrum and its evidence must come from the same captured measurement. "
                         "Capture the bands or accepted phases again if the measurement changed.")


def _native_search(slot: str, method: MethodRef) -> SearchPipelineMethod:
    if method != NATIVE_SEARCH_METHODS[slot]:
        raise ValueError("The recipe does not select an available built-in Match or Gain method.")
    return SearchPipelineMethod(slot, method, "Built-in Match" if slot == MATCH_SLOT else "Built-in Gain")


def _worker_method(spec: BackgroundMethodSpec) -> MethodSpec:
    if spec.slot == CUSTOM_SLOT:
        return spec
    if spec.slot == MATCH_SLOT:
        if spec.entrypoint is None:
            raise ValueError("Select an installed Match worker with a scorer entry point.")
        return SearchPipelineMethod(MATCH_SLOT, spec.method, spec.label, spec)
    return processing_method(spec.slot, spec.method, external=spec)


def _builtin_method_specs() -> list[MethodSpec]:
    specs: list[MethodSpec] = [processing_method(slot, ref) for slot, methods in NATIVE_PROCESSING_METHODS.items()
                               for ref in methods]
    specs.extend(_native_search(slot, ref) for slot, ref in NATIVE_SEARCH_METHODS.items())
    specs.append(TransformPipelineMethod(NATIVE_NORMALIZATION, "Normalize to maximum (0–1)"))
    return specs


def _describe_methods(specs: Iterable[MethodSpec]) -> tuple[MethodDescriptor, ...]:
    descriptions = []
    for spec in specs:
        inputs, outputs = method_ports(spec)
        try:
            defaults = method_parameters(spec, {})
        except ValueError:
            continue  # Malformed defaults in one extension must not hide other methods.
        runtime_id, provider_specs = _discovery_metadata(spec)
        descriptions.append(MethodDescriptor(
            spec.slot, spec.method, spec.label,
            tuple(PipelinePort(name, kind) for name, kind in inputs.items()),
            tuple(PipelinePort(name, kind) for name, kind in outputs.items()), defaults,
            runtime_id=runtime_id, provider_parameter_specs=provider_specs,
        ))
    return tuple(descriptions)


def builtin_method_descriptors() -> tuple[MethodDescriptor, ...]:
    """Describe the stock methods without a project, plugin registry or store."""
    return _describe_methods(_builtin_method_specs())


def _artifact_outputs(
    method: MethodRef, outputs: Mapping[str, str], inputs: Mapping[str, ScientificArtifact],
    execution: ProcessingPipelineResult,
) -> tuple[ScientificArtifact, ...]:
    if len(execution.outputs) != len(outputs) or {name for name, _, _ in execution.outputs} != outputs.keys():
        raise ValueError("Scientific results do not match the declared output ports.")
    run_id = new_project_object_id("workflow-step")
    input_refs = {name: artifact.ref for name, artifact in inputs.items()}
    return tuple(ScientificArtifact(
        ArtifactRef(outputs[name], new_project_object_id("artifact")), label, method, payload,
        inputs=tuple(dict.fromkeys(input_refs.values())), parameters=execution.parameters,
        effective_parameters=execution.effective_parameters, diagnostics=execution.diagnostics,
        input_bindings=input_refs, run_id=run_id, output_name=name,
    ) for name, label, payload in execution.outputs)


class ScientificStepExecutor:
    """Host-side method boundary used by workflows; not a public plugin service."""

    def __init__(self, releases: BackgroundReleases, analysis: AnalysisDispatcher) -> None:
        self.releases = releases
        self.analysis = analysis

    def available_methods(self) -> tuple[MethodDescriptor, ...]:
        specs = _builtin_method_specs()
        for spec in self.releases.available():
            if spec.slot in WORKER_SLOTS:
                try:
                    specs.append(_worker_method(spec))
                except ValueError:
                    continue
        specs.extend(SearchPipelineMethod(item.slot, item.method, item.label, item)
                     for item in self.analysis.available(GAIN_SLOT, for_desktop=True))
        specs.extend(TransformPipelineMethod(item.method, item.label, item)
                     for item in self.analysis.available(TRANSFORM_SLOT, for_desktop=True))
        return _describe_methods(specs)

    def resolve(
        self, slot: str, method: MethodRef, *, available_workers: Mapping[MethodRef, BackgroundMethodSpec] | None = None,
    ) -> MethodSpec:
        if not isinstance(slot, str) or slot not in _SLOTS:
            raise ValueError("This scientific method slot is not executable.")
        _check_method(method)
        if method.digest is None:
            if slot in SEARCH_SLOTS:
                return _native_search(slot, method)
            if slot == TRANSFORM_SLOT:
                if method != NATIVE_NORMALIZATION:
                    raise ValueError("This built-in spectrum transform is not available.")
                return TransformPipelineMethod(method, "Normalize to maximum (0–1)")
            return processing_method(slot, method)
        if slot in {GAIN_SLOT, TRANSFORM_SLOT}:
            item = self.analysis.resolve_method(slot, method, for_desktop=True)
            if slot == TRANSFORM_SLOT:
                return TransformPipelineMethod(item.method, item.label, item)
            return SearchPipelineMethod(item.slot, item.method, item.label, item)
        spec = (self.releases.resolve(method).spec if available_workers is None else available_workers.get(method))
        if spec is None or spec.slot != slot:
            raise ValueError(f"Install, enable and grant the exact {method.plugin_id} {method.version} "
                             f"release for {method.contribution_id}.")
        return _worker_method(spec)

    def execute(
        self, slot: str, method: MethodRef, inputs: Mapping[str, ScientificArtifact], parameters: Parameters, *,
        artifact_index: Mapping[ArtifactRef, ScientificArtifact] | None = None,
        processing: ProcessingStep | None = None,
    ) -> tuple[ScientificArtifact, ...]:
        return run_core_task(lambda: self._execute(slot, method, inputs, parameters, artifact_index, processing))

    def _execute(
        self, slot: str, method: MethodRef, inputs: Mapping[str, ScientificArtifact], parameters: Parameters,
        artifact_index: Mapping[ArtifactRef, ScientificArtifact] | None,
        processing: ProcessingStep | None,
    ) -> tuple[ScientificArtifact, ...]:
        checkpoint()
        spec = self.resolve(slot, method)
        expected, outputs = method_ports(spec)
        if (any(not isinstance(item, ScientificArtifact) for item in inputs.values())
                or {name: item.ref.kind for name, item in inputs.items()} != expected):
            raise ValueError("Scientific inputs do not match the declared ports.")
        parameters = method_parameters(spec, parameters)
        bound = {name: inputs[name] for name in expected}
        if isinstance(spec, BackgroundMethodSpec):
            artifacts = execute_custom(self.releases, method, parameters, tuple(bound.items()))
        else:
            if isinstance(spec, SearchPipelineMethod):
                _check_search_origin(slot, bound, artifact_index if artifact_index is not None else {})
                execution = spec.execute(bound, parameters, self.releases, self.analysis)
            else:
                spectrum = bound["spectrum"].payload
                if not isinstance(spectrum, SpectrumResult):
                    raise ValueError("Select a saved spectrum for this method.")
                if isinstance(spec, TransformPipelineMethod):
                    execution = spec.execute(spectrum.spectrum, parameters, self.analysis)
                else:
                    execution = spec.execute(spectrum.spectrum, parameters, self.releases, processing=processing)
            artifacts = _artifact_outputs(method, outputs, bound, execution)
        if (len(artifacts) != len(outputs) or
                {item.output_name or "output": item.ref.kind for item in artifacts} != outputs):
            raise ValueError("Scientific results do not match the declared output ports.")
        checkpoint()
        if self.resolve(slot, method) != spec:
            raise ValueError("The selected scientific method changed during execution.")
        return artifacts
