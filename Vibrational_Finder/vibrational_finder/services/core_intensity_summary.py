"""Raman's native intensity summary, executed through Scientific Core SDK v1."""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.core.scientific_core_runtime import CORE_VERSION, require_scientific_core
from vibrational_finder.io.scientific_artifact_codec import decode_artifact_payload, encode_artifact_payload
from vibrational_finder.metadata import METHOD_VERSION
from vibrational_finder.plugin_api.artifacts import (
    ArtifactDiagnostics, ScalarResult, ScientificArtifact, SpectrumResult, TableColumn, TableResult,
)
from vibrational_finder.plugin_api.background import MethodRef
from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.plugin_host.method_catalog import register_artifact_schema
from vibrational_finder.project_series import new_project_object_id


INTENSITY_SUMMARY = MethodRef("raman", "raman.artifacts.intensity-summary", METHOD_VERSION, None)
_PROJECT = "raman.intensity-summary"
_OUTPUTS = (("maximum", "scalar", "Maximum intensity"), ("extrema", "table", "Intensity extrema"))


def intensity_extrema(view):
    """Pure spectral calculation. Ties use the first measured channel."""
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
    return maximum, extrema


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
    from scientific_core.sdk import Application

    with Application() as app:
        return _summarize(app, source, method)


def register_summary(app, method):
    from scientific_core import ContentFingerprint, ObjectId, ObjectRevision, RevisionId, RevisionRef, SchemaRef, Snapshot
    from scientific_core.contracts import OperationContract, Port
    from scientific_core.plugins import Extension
    from scientific_core.provenance import MethodIdentity
    from scientific_core.registry import Capability
    from scientific_core.release import Release
    from scientific_core.schema import SchemaDescriptor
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
        maximum, extrema = intensity_extrema(view)
        return tuple(
            (role, ObjectRevision(
                new_ref(new_project_object_id("artifact")), Snapshot(schemas[role], _encoded(payload)),
                (frozen_input.ref,),
            ))
            for role, payload in (("maximum", maximum), ("extrema", extrema))
        )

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
    return app.plugins.select(capability), spectrum_schema, Snapshot(parameters_schema, b"{}"), new_ref


def _summarize(app, source, method):
    from scientific_core import ObjectRevision, Snapshot
    from scientific_core.project import ProjectChange
    from scientific_core.provenance import Binding
    from scientific_core.runtime import ValidationPolicy

    selection, spectrum_schema, parameters, new_ref = register_summary(app, method)
    opened = app.store.create(_PROJECT)
    frozen = ObjectRevision(new_ref(source.ref.id), Snapshot(spectrum_schema, _encoded(source.payload)))
    app.commands.apply("capture-saved-spectrum", ProjectChange(opened.revision, revisions=(frozen,)))
    app.permissions.grant(selection.release, "read", frozen.ref)
    run_id = new_project_object_id("run")
    change = app.runtime.prepare(
        _PROJECT, run_id, selection, (Binding("spectrum", frozen.ref),),
        parameters, validation=ValidationPolicy.REQUIRED,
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


def summarize_series(state, directory, *, max_steps=None):
    """One deterministic input per spectrum. Resume only the identical ordered series."""
    require_scientific_core()
    from scientific_core import ObjectRevision, Snapshot
    from scientific_core import SchemaRef
    from scientific_core.identity import ContractRef
    from scientific_core.project import ProjectChange
    from scientific_core.resources import Resources
    from scientific_core.workflow.adaptive import PlanLimits, PlanStep
    from scientific_core.workflow.incremental import Calculation, SelectedInput

    from vibrational_finder.plugin_host.background_history import spectrum_view_for_background
    from vibrational_finder.plugin_host.scientific_sdk import instrument_project

    n = len(state.raman_spectra)
    if not n:
        raise ValueError("Select a project containing spectra.")
    directory = Path(directory)
    create = not (directory / "journal").exists()
    with instrument_project(directory, create=create) as project:
        app = project.journal.app
        session = project.session
        method, schema, params, make_ref = register_summary(app, INTENSITY_SUMMARY)
        steps = []
        for i, trace in enumerate(state.raman_spectra):
            checkpoint()
            payload = _encoded(SpectrumResult(spectrum_view_for_background(trace)))
            name = f"input-{i}"
            key = sha256(trace.id.encode() + b"\0" + payload).hexdigest()
            ref = session.object_id(name)
            prior = session.command_receipt(name)
            if prior is None and session.command_receipt("series") is not None:
                raise ValueError("The series changed. Choose a new working directory.")
            if prior is None:
                row = ObjectRevision(make_ref(name), Snapshot(schema, payload))
                session.apply(name, ProjectChange(session.current().revision, (row.ref,), revisions=(row,)))
            saved = session.read(name)
            if saved.snapshot.payload != payload:
                raise ValueError("The series changed. Choose a new working directory.")
            app.permissions.grant(method.release, "read", saved.ref)
            calc = Calculation("s" + key, method, (SelectedInput("spectrum", ref),), params, method.release.digest)
            steps.append(PlanStep(calc, 60000, Resources(1, max(1 << 20, len(payload) * 16))))
        identity = sha256("".join(step.name for step in steps).encode()).hexdigest()
        if session.command_receipt("series") is None:
            marker = ObjectRevision(make_ref("series"), Snapshot(SchemaRef("raman.series", 1), identity.encode()))
            session.apply("series", ProjectChange(session.current().revision, (marker.ref,), revisions=(marker,)))
        if session.read("series").snapshot.payload != identity.encode():
            raise ValueError("The series changed. Choose a new working directory.")
        allowance = sum(step.resources.memory_bytes for step in steps)
        options = dict(rule=ContractRef("raman.series.summary", 1), limits=PlanLimits(n, 1, n*60000, allowance),
                       authorize=lambda s: s.calculation.selection == method)
        try:
            flow = project.plan("summary", **options)
        except KeyError as exc:
            if exc.args != ("summary",):
                raise
            flow = project.plan("summary", steps=tuple(steps), **options)
        available = project.resources.memory_status()["available_bytes"]
        max_step = max(step.resources.memory_bytes for step in steps)
        workers = max(1, min(n, project.resources.limits.slots, available // max_step))
        result = flow.run(max_steps=max_steps, max_workers=workers)
        rows = []
        for trace, step in zip(state.raman_spectra, steps):
            if step.name in result.outputs:
                outputs = {b.role: app.store.revisions.get(b.ref) for b in result.outputs[step.name]}
                table = decode_artifact_payload("table", json.loads(outputs["extrema"].snapshot.payload))
                rows.append(dict(id=trace.id, minimum=table.rows[0][1:], maximum=table.rows[1][1:],
                                 x_unit=trace.x_unit, y_unit=trace.y_unit))
        return dict(total=n, completed=len(rows), spectra=rows)
