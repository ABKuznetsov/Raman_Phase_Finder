"""Prepare and accept one built-in background correction through the Core SDK."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from hashlib import sha256
import json
from pathlib import Path

from vibrational_finder.cancellation import checkpoint, current_runtime_checkpoint
from vibrational_finder.core.incremental_processing import ProcessingStep
from vibrational_finder.core.scientific_core_runtime import require_scientific_core
from vibrational_finder.core.scientific_options import ARPLS_METHOD
from vibrational_finder.core.task_runtime import run_core_task
from vibrational_finder.plugin_api.background import BASELINE_SLOT, BackgroundResult, BaselineEstimate, Scalar, SpectrumView
from vibrational_finder.plugin_host.background_history import MaterializedBackground, background_input_digest
from vibrational_finder.project_series import new_project_object_id


@dataclass(frozen=True, slots=True)
class PreparedBackgroundResult(BackgroundResult):
    """A plot-compatible result carrying a transient, private Core proposal."""

    accept: Callable[[object, str, int, MaterializedBackground], BackgroundResult] = field(repr=False, compare=False)


def _encoded(value: object) -> bytes:
    return json.dumps(value, allow_nan=False, separators=(",", ":")).encode("ascii")


def prepare_arpls_background(
    spectrum: SpectrumView, parameters: Mapping[str, Scalar], *,
    generation: object, spectrum_id: str, processing_revision: int,
) -> PreparedBackgroundResult:
    """Evaluate the existing Raman solver on the frozen input; do not Apply yet."""
    checkpoint()
    require_scientific_core()
    from scientific_core import ContentFingerprint, ObjectId, ObjectRevision, RevisionId, RevisionRef, SchemaRef, Snapshot
    from scientific_core.contracts import OperationContract, Port
    from scientific_core.plugins import Extension
    from scientific_core.project import ProjectChange
    from scientific_core.provenance import Binding, ExecutionDetails, MethodIdentity
    from scientific_core.registry import Capability
    from scientific_core.release import Release
    from scientific_core.runtime import ExecutionOutcome
    from scientific_core.runtime.context import current_execution
    from scientific_core.sdk import Application
    from vibrational_finder.plugin_host.numerical_methods import execute_numerical_method

    project_id = "raman.background-preview"
    requested = dict(parameters)
    input_schema = SchemaRef("raman.background-spectrum", 1)
    output_schema = SchemaRef("raman.background-estimate", 1)
    parameter_schema = SchemaRef("raman.background-parameters", 1)
    contract = OperationContract(
        ARPLS_METHOD.contribution_id, ARPLS_METHOD.contract_version, (Port("spectrum", input_schema),),
        (Port("baseline", output_schema),), parameters=parameter_schema,
    )
    source_ref = RevisionRef(ObjectId("spectrum"), RevisionId("1"))
    output_ref = RevisionRef(ObjectId("baseline"), RevisionId("1"))
    input_digest = background_input_digest(spectrum)

    def calculate(inputs, parameter_snapshot):
        (_, frozen), = inputs
        if frozen.snapshot.payload != input_digest.encode("ascii"):
            raise ValueError("The preview input changed before execution.")
        options = json.loads(parameter_snapshot.payload)
        # A direct Core method gets a fresh context. Reattach the Finder checkpoint to it.
        token = current_runtime_checkpoint.set(current_execution().checkpoint)
        try:
            checkpoint()
            values = {"log10_lambda": options["log10_lambda"]} if options.get("log10_lambda") is not None else {}
            result = execute_numerical_method(
                BASELINE_SLOT, ARPLS_METHOD, spectrum, values, processing=ProcessingStep(generation),
            ).result
            checkpoint()
        finally:
            current_runtime_checkpoint.reset(token)
        if background_input_digest(result.input) != input_digest:
            raise ValueError("The background result was calculated for a different spectrum.")
        estimate = result.estimate
        revision = ObjectRevision(output_ref, Snapshot(output_schema, _encoded((
            estimate.baseline, estimate.backend, estimate.backend_version,
            dict(estimate.effective_parameters), estimate.warnings,
        ))), (frozen.ref,))
        return ExecutionOutcome(
            (("baseline", revision),), Snapshot(parameter_schema, _encoded(dict(estimate.effective_parameters))),
            ExecutionDetails(estimate.backend, estimate.backend_version or None,
                             tuple(warning for warning in estimate.warnings if warning.strip())),
        )

    app = Application()
    opened = app.store.create(project_id)
    source = ObjectRevision(
        source_ref, Snapshot(input_schema, input_digest.encode("ascii")),
    )
    app.commands.apply("capture-background-input", ProjectChange(opened.revision, revisions=(source,)))
    app.contracts.register(contract)
    code = Path(__file__).read_bytes()
    fingerprint = ContentFingerprint("raw-bytes-v1", sha256(code).hexdigest())
    release = Release(ARPLS_METHOD.plugin_id, ARPLS_METHOD.version, fingerprint)
    capability = Capability(
        release.provider_id, MethodIdentity(ARPLS_METHOD.contribution_id, "raman.native", release.version, fingerprint),
        contract.ref,
    )
    app.plugins.install(Extension(release, ((capability, calculate),)), code)
    app.permissions.grant(release, "read", source_ref)
    app.permissions.grant(release, "execute", contract.ref)
    run_id = new_project_object_id("run")
    parameter_snapshot = Snapshot(parameter_schema, _encoded(requested))
    change = run_core_task(lambda: app.runtime.prepare(
        project_id, run_id, app.plugins.select(capability), (Binding("spectrum", source_ref),),
        parameter_snapshot, requested_parameters=parameter_snapshot,
    ))
    checkpoint()
    proposed, = change.revisions
    estimate = BaselineEstimate(*json.loads(proposed.snapshot.payload))

    def accept(current_generation, current_id, current_revision, material):
        if current_generation is not generation:
            raise ValueError("The project changed. Preview the background again.")
        if (current_id != spectrum_id or current_revision != processing_revision or
                material.input_digest != input_digest or material.method != ARPLS_METHOD or
                material.parameters != requested or material.background_result.estimate is not estimate):
            raise ValueError("The spectrum or background settings changed. Preview the background again.")
        try:
            app.commands.apply(run_id, change)
        except PermissionError as exc:
            raise ValueError(f"Scientific Core refused to apply the background: {exc}") from exc
        # Keep only the materialized data, not the command session, in RPFF history.
        return BackgroundResult(spectrum, estimate)

    return PreparedBackgroundResult(spectrum, estimate, accept)
