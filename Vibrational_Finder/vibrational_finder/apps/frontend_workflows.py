"""Bind a displayed workflow to the exact definition and its saved inputs."""

from dataclasses import dataclass, replace
from uuid import uuid4

from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.plugin_api.analysis import GAIN_SLOT, MATCH_SLOT
from vibrational_finder.plugin_api.frontend import RecipeStep, WorkflowChoice
from vibrational_finder.plugin_api.processing import TRANSFORM_SLOT
from vibrational_finder.plugin_api.workflow import ArtifactBinding, PipelineDefinition, PipelinePort, PipelineRunRequest
from vibrational_finder.plugins import RegisteredContribution


_OVERRIDABLE = {MATCH_SLOT, GAIN_SLOT, TRANSFORM_SLOT}


def saved_inputs(artifacts, port):
    from vibrational_finder.interface_model.scientific_results import result_label
    return tuple((f"{index}. {result_label(item)} · {item.method.plugin_id}", item)
                 for index, item in enumerate(artifacts, 1) if item.ref.kind == port.artifact_kind)


def open_recipe(path, runtime):
    from vibrational_finder.io.workflow_recipe import read_workflow_recipe
    definition = read_workflow_recipe(path.absolute())
    return WorkflowSelection.from_definition(definition, definition.label, methods=recipe_methods(definition, runtime))


def recipe_methods(definition, runtime):
    if not any(step.slot in _OVERRIDABLE for step in definition.steps):
        return ()
    return runtime.available_methods()


def recipe_steps(definition, methods):
    return tuple(RecipeStep(step.id, step.method, tuple(
        item for item in methods if step.slot in _OVERRIDABLE and item.slot == step.slot and item.method != step.method
    )) for step in definition.steps)


def apply_recipe_overrides(definition, choices, overrides):
    if not overrides:
        return definition
    by_step = {step.id: step.alternatives for step in choices}
    updated = {}
    for key, method in overrides:
        if key in updated:
            raise ValueError("Choose a method only once for each workflow step.")
        match = next((item for item in by_step.get(key, ()) if item.method == method), None)
        if match is None:
            raise ValueError("This method is unavailable for the workflow step.")
        updated[key] = match
    steps = []
    for step in definition.steps:
        method = updated.get(step.id)
        if method is not None:
            parameters = dict(method.default_parameters)
            for key in ("result_limit", "background_corrected"):
                if key in parameters and key in step.parameters:
                    parameters[key] = step.parameters[key]
            step = replace(step, method=method.method, parameters=parameters)
        steps.append(step)
    return replace(definition, steps=tuple(steps))


@dataclass(frozen=True, slots=True)
class WorkflowSelection:
    choice: WorkflowChoice
    definition: PipelineDefinition
    provider: RegisteredContribution | None = None

    @classmethod
    def from_definition(cls, definition, label, provider=None, *, methods=()):
        if not all(isinstance(port, PipelinePort) for port in definition.inputs):
            raise ValueError("This workflow has an invalid port declaration.")
        choice = WorkflowChoice(ArtifactRef("workflow", uuid4().hex), label, definition.inputs,
                                tuple(port.name for port in definition.outputs), recipe_steps(definition, methods))
        return cls(choice, definition, provider)

    def prepare(self, runtime, targets, overrides=()):
        ports = self.choice.inputs
        if len(ports) != len(targets) or any(not isinstance(ref, ArtifactRef) or port.artifact_kind != ref.kind
                                               for port, ref in zip(ports, targets)):
            raise ValueError("Choose a saved result of the declared type for every workflow input.")
        bindings = tuple(ArtifactBinding(port.name, ref) for port, ref in zip(ports, targets, strict=True))
        definition = apply_recipe_overrides(self.definition, self.choice.steps, overrides)
        return runtime.prepare(PipelineRunRequest(definition, bindings), provider=self.provider)


def installed_workflows(runtime):
    return tuple(
        WorkflowSelection.from_definition(
            entry.contribution.implementation,
            f"{entry.contribution.label} · {entry.plugin_id} / {entry.contribution.id} {entry.plugin_version}",
            entry,
        )
        for entry in runtime.available() if entry.release is not None
    )
