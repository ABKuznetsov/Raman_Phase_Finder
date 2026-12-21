"""Publish a typed result from an approved, independent scientific method."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from threading import Event

from vibrational_finder.cancellation import checkpoint, current_cancel_event
from vibrational_finder.plugin_api.artifacts import MAX_SCIENTIFIC_ARTIFACTS, ScientificArtifact, validate_artifacts
from vibrational_finder.plugin_api.background import MethodRef, normalize_parameters
from vibrational_finder.plugin_api.common import ArtifactRef, Parameters, freeze_parameters
from vibrational_finder.plugin_api.custom_analysis import CUSTOM_SLOT
from vibrational_finder.plugin_host.background_releases import BackgroundMethodSpec, BackgroundReleases, VerifiedBackgroundRelease
from vibrational_finder.project_document import ProjectDocument
from vibrational_finder.project_series import new_project_object_id
from vibrational_finder.scientific_results_controller import ScientificResultsController


@dataclass(frozen=True, slots=True)
class CustomAnalysisRequest:
    generation: object = field(repr=False)
    revision: int
    inputs: tuple[tuple[str, ScientificArtifact], ...]
    method: MethodRef
    parameters: Parameters


@dataclass(frozen=True, slots=True)
class CustomAnalysisOutcome:
    request: CustomAnalysisRequest
    artifacts: tuple[ScientificArtifact, ...]
    _cancel_event: Event | None = field(default=None, repr=False, compare=False)

    @property
    def artifact(self) -> ScientificArtifact:
        """The first result, used to focus the viewer and for older callers."""
        return self.artifacts[0]


def _resolve_custom(
    releases: BackgroundReleases, method: MethodRef, inputs: tuple[tuple[str, ScientificArtifact], ...],
) -> VerifiedBackgroundRelease:
    release = releases.resolve(method)
    spec = release.spec
    expected = (tuple((port.name, port.kind) for port in spec.input_ports)
                if spec.input_ports else (("input", spec.input_kind),))
    supplied = tuple((name, artifact.ref.kind) for name, artifact in inputs)
    if spec.slot != CUSTOM_SLOT or not spec.entrypoint or supplied != expected or not (spec.output_ports or spec.output_kind):
        raise ValueError("The exact analysis method does not accept this scientific result.")
    return release


def execute_custom(
    releases: BackgroundReleases, method: MethodRef, parameters: Parameters,
    inputs: tuple[tuple[str, ScientificArtifact], ...],
) -> tuple[ScientificArtifact, ...]:
    """Execute on detached inputs without reading or writing a project document."""
    checkpoint()
    release = _resolve_custom(releases, method, inputs)
    spec = release.spec
    assert spec.entrypoint is not None
    values = normalize_parameters(spec.parameters, parameters)
    event = current_cancel_event.get()
    cancelled = event.is_set if event is not None else None
    run_id = None
    if spec.output_ports:
        result = releases.runner.custom_outputs(
            release.source, {name: item.payload for name, item in inputs}, values,
            input_kinds={port.name: port.kind for port in spec.input_ports},
            output_kinds={port.name: port.kind for port in spec.output_ports},
            entrypoint=spec.entrypoint, cancelled=cancelled,
        )
        run_id = new_project_object_id("analysis-run")
        outputs = tuple((port.name, port.label, port.kind, result.outputs[port.name]) for port in spec.output_ports)
    else:
        assert spec.output_kind is not None
        if spec.input_ports:
            result = releases.runner.custom_named(
                release.source, {name: item.payload for name, item in inputs}, values,
                input_kinds={port.name: port.kind for port in spec.input_ports},
                output_kind=spec.output_kind, entrypoint=spec.entrypoint, cancelled=cancelled,
            )
        else:
            (_, selected), = inputs
            result = releases.runner.custom(
                release.source, selected.payload, values, input_kind=selected.ref.kind,
                output_kind=spec.output_kind, entrypoint=spec.entrypoint, cancelled=cancelled,
            )
        outputs = ((None, spec.label, spec.output_kind, result.payload),)
    checkpoint()
    refs = {name: item.ref for name, item in inputs}
    return tuple(ScientificArtifact(
        ArtifactRef(kind, new_project_object_id("artifact")),
        label, method, payload, inputs=tuple(dict.fromkeys(refs.values())), parameters=values,
        effective_parameters=result.effective_parameters, diagnostics=result.diagnostics,
        input_bindings=refs if spec.input_ports else {},
        run_id=run_id, output_name=name,
    ) for name, label, kind, payload in outputs)


class CustomAnalysisWork:
    """Run on detached input; publish the entire output batch on the document owner thread."""

    def __init__(self, document: ProjectDocument, releases: BackgroundReleases) -> None:
        self.document = document
        self.releases = releases
        self._results = ScientificResultsController(document)

    def methods_for(self, kind: str) -> tuple[BackgroundMethodSpec, ...]:
        return tuple(spec for spec in self.releases.available()
                     if spec.slot == CUSTOM_SLOT and (
                         spec.input_kind == kind or any(port.kind == kind for port in spec.input_ports)
                     ))

    def make_request(
        self, method: MethodRef, input_ref: ArtifactRef | Mapping[str, ArtifactRef], parameters: Parameters | None = None,
    ) -> CustomAnalysisRequest:
        doc = self.document
        spec = next((item for item in self.releases.available() if item.method == method and item.slot == CUSTOM_SLOT), None)
        if spec is None:
            raise ValueError("The exact custom analysis method is not available.")
        required = len(spec.output_ports) or 1
        available = MAX_SCIENTIFIC_ARTIFACTS - len(doc.state.artifacts)
        if required > available:
            raise ValueError(f"This method needs {required} result slots, but only {available} are available in the project.")
        if spec.input_ports:
            if not isinstance(input_ref, Mapping) or set(input_ref) != {port.name for port in spec.input_ports}:
                raise ValueError("Select exactly one saved result for each declared input.")
            inputs = tuple((port.name, self._results.resolve(input_ref[port.name])) for port in spec.input_ports)
            for port, (_, artifact) in zip(spec.input_ports, inputs, strict=True):
                if port.kind != artifact.ref.kind:
                    raise ValueError(f"{port.label} needs a saved {port.kind} result.")
        else:
            artifact = self._results.resolve(input_ref)
            if spec.input_kind != artifact.ref.kind:
                raise ValueError(f"This method needs a saved {spec.input_kind} result.")
            inputs = (("input", artifact),)
        values = normalize_parameters(spec.parameters, parameters if parameters is not None else {})
        return CustomAnalysisRequest(doc._generation, doc.revision, inputs, method, freeze_parameters(values))

    def run(self, request: CustomAnalysisRequest) -> CustomAnalysisOutcome:
        event = current_cancel_event.get()
        artifacts = execute_custom(self.releases, request.method, request.parameters, request.inputs)
        return CustomAnalysisOutcome(request, artifacts, event)

    def apply_if_current(self, outcome: CustomAnalysisOutcome) -> bool:
        doc, request = self.document, outcome.request
        event = outcome._cancel_event
        if (doc._generation is not request.generation or doc.revision != request.revision
                or (event is not None and event.is_set())):
            return False
        try:
            if any(self._results.resolve(item.ref) != item for _, item in request.inputs):
                return False
            spec = _resolve_custom(self.releases, request.method, request.inputs).spec
            expected = (tuple((port.name, port.kind) for port in spec.output_ports)
                        if spec.output_ports else ((None, spec.output_kind),))
            if tuple((item.output_name, item.ref.kind) for item in outcome.artifacts) != expected:
                return False
            if spec.output_ports and len({item.run_id for item in outcome.artifacts}) != 1:
                return False
            artifacts = validate_artifacts((*doc.state.artifacts, *outcome.artifacts))
        except (OSError, ValueError, RecursionError):
            return False
        if event is not None and event.is_set():
            return False
        doc.state.artifacts = artifacts
        doc.mark_changed()
        return True
