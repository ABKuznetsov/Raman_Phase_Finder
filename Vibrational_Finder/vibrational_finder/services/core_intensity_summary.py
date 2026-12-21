"""Raman's native intensity summary, executed through Scientific Core SDK v1."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.core.scientific_core_runtime import CORE_VERSION, require_scientific_core
from vibrational_finder.io.scientific_artifact_codec import decode_artifact_payload, encode_artifact_payload
from vibrational_finder.plugin_api.artifacts import (
    ArtifactDiagnostics, ScalarResult, ScientificArtifact, SpectrumResult, TableColumn, TableResult,
)
from vibrational_finder.plugin_api.background import MethodRef
from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.plugin_host.method_catalog import register_artifact_schema
from vibrational_finder.project_series import new_project_object_id


_PROJECT = "raman.intensity-summary"
_OUTPUTS = (("maximum", "scalar", "Maximum intensity"), ("extrema", "table", "Intensity extrema"))


def _encoded(payload: SpectrumResult | ScalarResult | TableResult) -> bytes:
    return json.dumps(
        encode_artifact_payload(payload), ensure_ascii=False, allow_nan=False, separators=(",", ":"),
    ).encode("utf-8")


def summarize_saved_spectrum(
    source: ScientificArtifact, method: MethodRef,
) -> tuple[ScientificArtifact, ScientificArtifact]:
    """Accept an exact saved input and return both committed outputs for RPFF."""
    if type(source.payload) is not SpectrumResult:
        raise ValueError("Select a saved spectrum for the intensity summary.")
    checkpoint()
    require_scientific_core()
    from scientific_core import ContentFingerprint, ObjectId, ObjectRevision, RevisionId, RevisionRef, SchemaRef, Snapshot
    from scientific_core.contracts import OperationContract, Port
    from scientific_core.plugins import Extension
    from scientific_core.project import ProjectChange
    from scientific_core.provenance import Binding, MethodIdentity
    from scientific_core.registry import Capability
    from scientific_core.release import Release
    from scientific_core.runtime import ValidationPolicy
    from scientific_core.schema import SchemaDescriptor
    from scientific_core.sdk import Application

    app = Application()
    spectrum_schema = register_artifact_schema(app.schemas, "spectrum")
    parameters_schema = SchemaRef("raman.intensity-summary.parameters", 1)
    schemas = {role: register_artifact_schema(app.schemas, kind) for role, kind, _ in _OUTPUTS}

    def validator(kind: str):
        def validate(snapshot) -> bool:
            if type(snapshot) is not Snapshot:
                return False
            try:
                decode_artifact_payload(kind, json.loads(snapshot.payload.decode("utf-8")))
            except (TypeError, ValueError):
                return False
            return True
        return validate

    app.schemas.register_validator(spectrum_schema, validator("spectrum"))
    for role, kind, _ in _OUTPUTS:
        app.schemas.register_validator(schemas[role], validator(kind))
    app.schemas.register(SchemaDescriptor(parameters_schema, "Intensity summary takes no parameters.", "json"))
    app.schemas.register_validator(parameters_schema, lambda snapshot: type(snapshot) is Snapshot and snapshot.payload == b"{}")
    contract = OperationContract(
        method.contribution_id, method.contract_version, (Port("spectrum", spectrum_schema),),
        tuple(Port(role, schemas[role]) for role, _, _ in _OUTPUTS), parameters=parameters_schema,
    )

    def new_ref(object_id: str) -> RevisionRef:
        return RevisionRef(ObjectId(object_id), RevisionId("1"))

    def calculate(inputs, _parameters):
        (_, frozen_input), = inputs
        view = decode_artifact_payload("spectrum", json.loads(frozen_input.snapshot.payload)).spectrum
        indices = range(len(view.y))
        low = min(indices, key=view.y.__getitem__)
        high = max(indices, key=view.y.__getitem__)
        maximum = ScalarResult(view.y[high], view.y_unit)
        extrema = TableResult(
            (
                TableColumn("extremum", "Extremum", "text"),
                TableColumn("position", "Position", "number", view.x_unit),
                TableColumn("intensity", "Intensity", "number", view.y_unit),
            ),
            (("Minimum", view.x[low], view.y[low]), ("Maximum", view.x[high], view.y[high])),
        )
        return tuple(
            (role, ObjectRevision(
                new_ref(new_project_object_id("artifact")), Snapshot(schemas[role], _encoded(payload)),
                (frozen_input.ref,),
            ))
            for role, payload in (("maximum", maximum), ("extrema", extrema))
        )

    opened = app.store.create(_PROJECT)
    frozen = ObjectRevision(new_ref(source.ref.id), Snapshot(spectrum_schema, _encoded(source.payload)))
    app.commands.apply("capture-saved-spectrum", ProjectChange(opened.revision, revisions=(frozen,)))
    app.contracts.register(contract)
    code = Path(__file__).read_bytes()
    fingerprint = ContentFingerprint("raw-bytes-v1", sha256(code).hexdigest())
    release = Release(method.plugin_id, method.version, fingerprint)
    capability = Capability(
        release.provider_id, MethodIdentity(method.contribution_id, "raman.native", method.version, fingerprint),
        contract.ref,
    )
    app.plugins.install(Extension(release, ((capability, calculate),)), code)
    app.permissions.grant(release, "execute", contract.ref)
    app.permissions.grant(release, "read", frozen.ref)
    run_id = new_project_object_id("run")
    change = app.runtime.prepare(
        _PROJECT, run_id, app.plugins.select(capability), (Binding("spectrum", frozen.ref),),
        Snapshot(parameters_schema, b"{}"), validation=ValidationPolicy.REQUIRED,
    )
    checkpoint()
    app.commands.apply(run_id, change)
    run = app.store.provenance.get(run_id)
    output_refs = {binding.role: binding.ref for binding in run.outputs}
    results = []
    for role, kind, title in _OUTPUTS:
        revision = app.store.revisions.get(output_refs[role])
        payload = decode_artifact_payload(kind, json.loads(revision.snapshot.payload))
        results.append(ScientificArtifact(
            ArtifactRef(kind, revision.ref.object_id.value), title, method, payload,
            inputs=(source.ref,), input_bindings={"spectrum": source.ref}, run_id=run.run_id, output_name=role,
            diagnostics=ArtifactDiagnostics(backend="scientific_core", backend_version=CORE_VERSION),
        ))
    return results[0], results[1]
