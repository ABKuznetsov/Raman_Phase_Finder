"""Execute a manually selected workflow of pinned scientific methods."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
import re
from threading import Event

from vibrational_finder.cancellation import (
    checkpoint, current_cancel_event, current_task_progress, report_task_progress,
)
from vibrational_finder.core.app_paths import app_data_root
from vibrational_finder.core.incremental_processing import ProcessingStep
from vibrational_finder.core.task_runtime import run_core_task
from vibrational_finder.plugin_api.artifacts import (
    ARTIFACT_KINDS, MAX_SCIENTIFIC_ARTIFACTS, ScientificArtifact, validate_artifacts,
)
from vibrational_finder.plugin_api.background import MethodRef
from vibrational_finder.plugin_api.workflow import (
    PIPELINE_SLOT, ArtifactBinding, MethodDescriptor, PipelineBinding, PipelineDefinition, PipelineInput,
    PipelinePort, PipelineRunRequest, PipelineRunResult, PipelineStep, StepOutput,
)
from vibrational_finder.plugin_host.analysis_dispatch import AnalysisDispatcher
from vibrational_finder.plugin_host.background_releases import BackgroundReleases
from vibrational_finder.plugin_host.scientific_executor import (
    WORKER_SLOTS, ScientificStepExecutor, method_parameters, method_ports,
)
from vibrational_finder.plugins import PluginRegistry, RegisteredContribution, get_registry
from vibrational_finder.plugins.installed_loader import require_active_contribution
from vibrational_finder.plugins.package_store import PluginStore
from vibrational_finder.project_document import ProjectDocument
from vibrational_finder.scientific_results_controller import ScientificResultsController


_NAME = re.compile(r"[a-z][a-z0-9_]{0,47}")
_STEP_UNITS = 1000


@contextmanager
def _step_progress(finished: int, step_count: int, step_id: str) -> Iterator[None]:
    observer = current_task_progress.get()
    if observer is None:
        yield
        return

    start = finished * _STEP_UNITS
    overall_total = step_count * _STEP_UNITS
    last_units, last_message = 0, step_id
    report_task_progress(start, overall_total, step_id)

    def forward(completed: int, total: int | None, message: str) -> None:
        nonlocal last_units, last_message
        # An unknown local total does not undo measured progress. Keep the final
        # unit for the host, which still has to accept and record the step's result.
        units = min(_STEP_UNITS - 1, completed * _STEP_UNITS // total) if total else 0
        units = max(last_units, units)
        detail = f"{step_id}: {message}" if message else step_id
        if (units, detail) != (last_units, last_message):
            last_units, last_message = units, detail
            observer(start + units, overall_total, detail)

    token = current_task_progress.set(forward)
    try:
        yield
    finally:
        current_task_progress.reset(token)


def _named(items) -> dict:
    pairs = tuple(items)
    if any(not isinstance(name, str) or not _NAME.fullmatch(name) for name, _ in pairs):
        raise ValueError("Pipeline ports require a stable lowercase name.")
    result = dict(pairs)
    if len(result) != len(pairs) or len(result) > 8:
        raise ValueError("Pipeline ports must have unique names (up to eight).")
    return result


def _ports(ports: tuple[PipelinePort, ...]) -> dict[str, str]:
    if not isinstance(ports, tuple) or len(ports) > 8 or any(not isinstance(port, PipelinePort) for port in ports):
        raise ValueError("A pipeline requires typed port declarations.")
    result = _named((port.name, port.artifact_kind) for port in ports)
    if any(not isinstance(kind, str) or kind not in ARTIFACT_KINDS for kind in result.values()):
        raise ValueError("Unsupported scientific artifact type.")
    return result


def _named_sources(bindings: tuple[PipelineBinding, ...]) -> dict[str, PipelineInput | StepOutput]:
    if (not isinstance(bindings, tuple) or len(bindings) > 8
            or any(not isinstance(item, PipelineBinding) for item in bindings)):
        raise ValueError("A pipeline requires typed input and output bindings.")
    sources = _named((item.name, item.source) for item in bindings)
    if any(not isinstance(source, (PipelineInput, StepOutput))
           or not isinstance(source.name, str) or not _NAME.fullmatch(source.name)
           or (isinstance(source, StepOutput)
               and (not isinstance(source.step_id, str) or not _NAME.fullmatch(source.step_id)))
           for source in sources.values()):
        raise ValueError("Invalid pipeline binding source.")
    return sources


@dataclass(frozen=True, slots=True)
class PreparedPipeline:
    generation: object = field(repr=False)
    revision: int
    inputs: tuple[tuple[str, ScientificArtifact], ...]
    steps: tuple[PipelineStep, ...]
    definition: PipelineDefinition
    provider: RegisteredContribution | None = None
    saved_artifacts: tuple[ScientificArtifact, ...] = field(default=(), repr=False)


@dataclass(frozen=True, slots=True)
class PipelineOutcome:
    prepared: PreparedPipeline
    result: PipelineRunResult
    artifacts: tuple[ScientificArtifact, ...]
    cancel_event: Event | None = field(default=None, repr=False, compare=False)
    reused_steps: tuple[str, ...] = ()


class PipelineRuntime:
    """Prepare on the owner thread, run detached, then publish the whole run at once."""

    def __init__(
        self, document: ProjectDocument, releases: BackgroundReleases, *,
        registry: PluginRegistry | None = None, store: PluginStore | None = None,
    ) -> None:
        self.document = document
        self.releases = releases
        self.registry = get_registry() if registry is None else registry
        self.store = PluginStore(app_data_root() / "plugins") if store is None else store
        self._results = ScientificResultsController(document)
        self._executor = ScientificStepExecutor(releases, AnalysisDispatcher(registry=self.registry, store=self.store))

    def available(self) -> tuple[RegisteredContribution, ...]:
        recipes = []
        for entry in self.registry.contributions(PIPELINE_SLOT):
            try:
                self._provider_definition(entry)
            except (OSError, ValueError, RecursionError):
                continue
            recipes.append(entry)
        return tuple(recipes)

    def available_methods(self) -> tuple[MethodDescriptor, ...]:
        """Describe valid recipe step targets without running methods or opening input data."""
        return self._executor.available_methods()

    def _provider_definition(self, entry: RegisteredContribution) -> PipelineDefinition:
        require_active_contribution(entry, self.registry, self.store)
        item = entry.contribution
        if (item.slot != PIPELINE_SLOT or not isinstance(item.implementation, PipelineDefinition)
                or item.implementation.id != item.id):
            raise ValueError("The pipeline declaration does not match the installed contribution.")
        return item.implementation

    def prepare(
        self, request: PipelineRunRequest, *, provider: RegisteredContribution | None = None,
    ) -> PreparedPipeline:
        definition = request.definition
        if (not isinstance(definition, PipelineDefinition) or not isinstance(definition.steps, tuple)
                or not 1 <= len(definition.steps) <= 16
                or any(not isinstance(step, PipelineStep) for step in definition.steps)
                or not definition.outputs):
            raise ValueError("A pipeline needs 1–16 steps and at least one named result.")
        if provider is not None and definition is not self._provider_definition(provider):
            raise ValueError("The pipeline no longer matches the selected provider.")
        inputs = _ports(definition.inputs)
        if (not isinstance(request.inputs, tuple) or len(request.inputs) > 8
                or any(not isinstance(binding, ArtifactBinding) for binding in request.inputs)):
            raise ValueError("Select typed saved workflow inputs.")
        specified = _named((binding.name, binding.artifact) for binding in request.inputs)
        if specified.keys() != inputs.keys():
            raise ValueError("Select exactly one saved result for each pipeline input.")
        values = {name: self._results.resolve(specified[name]) for name in inputs}
        if any(artifact.ref.kind != inputs[name] for name, artifact in values.items()):
            raise ValueError("A selected result does not match the declared pipeline input type.")

        needs_worker = any(isinstance(step.slot, str) and step.slot in WORKER_SLOTS
                           and isinstance(step.method, MethodRef) and step.method.digest is not None
                           for step in definition.steps)
        specs = {spec.method: spec for spec in self.releases.available()} if needs_worker else {}
        finished: dict[str, dict[str, str]] = {}
        output_count = 0
        steps = []

        def kind_of(source):
            if isinstance(source, PipelineInput):
                return inputs.get(source.name)
            if isinstance(source, StepOutput):
                return finished.get(source.step_id, {}).get(source.name)
            return None

        for step in definition.steps:
            if not isinstance(step.id, str) or not _NAME.fullmatch(step.id) or step.id in finished:
                raise ValueError("Each pipeline step needs a unique stable name.")
            try:
                spec = self._executor.resolve(step.slot, step.method, available_workers=specs)
                expected_in, expected_out = method_ports(spec)
                supplied = {name: kind_of(source) for name, source in _named_sources(step.inputs).items()}
                if supplied != expected_in or _ports(step.outputs) != expected_out:
                    raise ValueError("Pipeline bindings do not match the selected method's ports.")
                steps.append(replace(step, parameters=method_parameters(spec, step.parameters)))
            except (OSError, ValueError, RecursionError) as exc:
                raise ValueError(f"{step.id}: {exc}") from exc
            finished[step.id] = expected_out
            output_count += len(expected_out)
        if any(kind_of(source) is None for source in _named_sources(definition.outputs).values()):
            raise ValueError("A pipeline result must reference an existing artifact port.")
        if output_count + len(self.document.state.artifacts) > MAX_SCIENTIFIC_ARTIFACTS:
            raise ValueError("The project does not have enough slots to retain this run and its provenance.")
        return PreparedPipeline(
            self.document._generation, self.document.revision, tuple(values.items()),
            tuple(steps), definition, provider, tuple(self.document.state.artifacts),
        )

    def run(self, prepared: PreparedPipeline) -> PipelineOutcome:
        def is_current() -> bool:
            return self.document._generation is prepared.generation and self.document.revision == prepared.revision

        return run_core_task(lambda: self._run(prepared), is_current=is_current)

    def _run(self, prepared: PreparedPipeline) -> PipelineOutcome:
        if prepared.provider is not None:
            self._provider_definition(prepared.provider)
        originals = dict(prepared.inputs)
        index = {item.ref: item for item in prepared.saved_artifacts}
        index.update((item.ref, item) for item in originals.values())
        produced: dict[tuple[str, str], ScientificArtifact] = {}
        artifacts: list[ScientificArtifact] = []
        seen_steps: dict[str, PipelineStep] = {}
        lineage: dict[str, frozenset[str]] = {}
        processing: dict[str, ProcessingStep] = {}

        def artifact_for(source: PipelineInput | StepOutput) -> ScientificArtifact:
            if isinstance(source, PipelineInput):
                return originals[source.name]
            return produced[source.step_id, source.name]

        step_count = len(prepared.steps)
        for finished, step in enumerate(prepared.steps):
            checkpoint()
            bindings = {binding.name: artifact_for(binding.source) for binding in step.inputs}
            source = next((item.source for item in step.inputs if item.name == "spectrum"), None)
            processing[step.id] = (processing[source.step_id].then(source.name)
                                   if isinstance(source, StepOutput) else ProcessingStep(prepared.generation))
            producing_steps = {binding.source.step_id for binding in step.inputs
                               if isinstance(binding.source, StepOutput)}
            ancestors = frozenset(producing_steps).union(*(lineage[item] for item in producing_steps))
            external_ancestors = tuple(item for key, item in seen_steps.items()
                                       if key in ancestors and item.method.digest is not None)
            try:
                with _step_progress(finished, step_count, step.id):
                    if external_ancestors:
                        # Hand a prior result to a new method only while its provider is still approved.
                        active = ({item.method: item for item in self.releases.available()}
                                  if any(item.slot in WORKER_SLOTS for item in external_ancestors) else {})
                        for upstream in external_ancestors:
                            self._executor.resolve(upstream.slot, upstream.method, available_workers=active)
                    results = self._executor.execute(
                        step.slot, step.method, bindings, step.parameters, artifact_index=index,
                        processing=processing[step.id],
                    )
            except (OSError, ValueError, RecursionError) as exc:
                raise ValueError(f"{step.id}: {exc}") from exc
            seen_steps[step.id] = step
            lineage[step.id] = ancestors
            for artifact in results:
                index[artifact.ref] = artifact
                produced[step.id, artifact.output_name or "output"] = artifact
                artifacts.append(artifact)
        checkpoint()
        outputs = tuple(ArtifactBinding(binding.name, artifact_for(binding.source).ref)
                        for binding in prepared.definition.outputs)
        if step_count:
            report_task_progress(step_count * _STEP_UNITS, step_count * _STEP_UNITS, prepared.steps[-1].id)
        reused = tuple(name for name, item in processing.items() if item.reused)
        return PipelineOutcome(prepared, PipelineRunResult(outputs), tuple(artifacts), current_cancel_event.get(), reused)

    def apply_if_current(self, outcome: PipelineOutcome) -> bool:
        prepared = outcome.prepared
        doc, event = self.document, outcome.cancel_event
        if (doc._generation is not prepared.generation or doc.revision != prepared.revision
                or (event is not None and event.is_set())):
            return False
        try:
            if prepared.provider is not None:
                self._provider_definition(prepared.provider)
            if any(self._results.resolve(artifact.ref) != artifact for _, artifact in prepared.inputs):
                return False
            for slot, method in dict.fromkeys((step.slot, step.method) for step in prepared.steps):
                self._executor.resolve(slot, method)
            combined = validate_artifacts((*doc.state.artifacts, *outcome.artifacts))
        except (OSError, ValueError, RecursionError):
            return False
        if event is not None and event.is_set():
            return False
        doc.state.artifacts = combined
        doc.mark_changed()
        return True
