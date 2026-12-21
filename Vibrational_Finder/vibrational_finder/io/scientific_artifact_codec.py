"""Encode detached scientific result data without resolving a method or running code."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, fields
import json
from typing import Protocol, cast

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.plugin_api.artifacts import (
    ARTIFACT_KINDS, MAX_ACCEPTED_PHASES, MAX_ARTIFACT_INPUT_BINDINGS, MAX_BANDS, MAX_DIAGNOSTIC_WARNINGS,
    MAX_REFERENCE_BANDS, MAX_REFERENCES, MAX_SCIENTIFIC_ARTIFACTS, MAX_SPECTRUM_POINTS, MAX_TABLE_CELLS,
    MAX_TABLE_COLUMNS, MAX_TABLE_ROWS, AcceptedPhaseSnapshot, AcceptedPhasesResult, ArtifactDiagnostics,
    ArtifactPayload, BandsResult, ReferenceLines, ReferenceSetResult, ScalarResult, ScientificArtifact,
    SpectrumResult, TableColumn, TableResult, validate_artifacts,
)
from vibrational_finder.plugin_api.background import MethodRef, Scalar, SpectrumView
from vibrational_finder.plugin_api.common import ArtifactRef, BandView
from vibrational_finder.plugin_api.data import ReferenceKey


SCIENTIFIC_ASSET_KINDS = ("spectrum", "bands", "table", "references", "accepted_phases")
_ARTIFACT_FIELDS = {"ref", "title", "method", "payload", "inputs", "parameters", "source_spectrum_id", "input_digest"}
_OPTIONAL_ARTIFACT_FIELDS = {"effective_parameters", "diagnostics", "input_bindings"}
_RUN_FIELDS = {"run_id", "output_name"}
_DIAGNOSTIC_FIELDS = {item.name for item in fields(ArtifactDiagnostics)}
_METHOD_FIELDS = {item.name for item in fields(MethodRef)}
_BAND_FIELDS = {item.name for item in fields(BandView)}
_COLUMN_FIELDS = {item.name for item in fields(TableColumn)}
_REFERENCE_KEY_FIELDS = {item.name for item in fields(ReferenceKey)}
_REFERENCE_LINES_FIELDS = {item.name for item in fields(ReferenceLines)}
_ACCEPTED_PHASE_FIELDS = {item.name for item in fields(AcceptedPhaseSnapshot)}


class ScientificAssetWriter(Protocol):
    def store_scientific_asset(self, kind: str, payload: bytes) -> str: ...


class ScientificAssetReader(Protocol):
    def load_scientific_asset(self, kind: str, member: str) -> bytes: ...


def _object(value: object, fields: set[str], context: str, *, optional: Iterable[str] = ()) -> dict:
    if not isinstance(value, dict) or not fields <= value.keys() <= fields.union(optional):
        raise ValueError(f"Invalid {context} fields in scientific artifact.")
    return value


def _array(value: object, limit: int, context: str) -> list:
    if not isinstance(value, list) or len(value) > limit:
        raise ValueError(f"Scientific artifact {context} must be an array of at most {limit} items.")
    return value


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate object key in a scientific artifact asset.")
        result[key] = value
    return result


def encode_artifact_payload(value: ArtifactPayload) -> dict[str, object]:
    """Encode the four worker-compatible payload kinds as detached JSON values."""
    if type(value) is SpectrumResult:
        view = value.spectrum
        return {"x": list(view.x), "y": list(view.y), "x_unit": view.x_unit, "y_unit": view.y_unit}
    if type(value) is BandsResult:
        return {"bands": [asdict(item) for item in value.bands], "x_unit": value.x_unit, "y_unit": value.y_unit}
    if type(value) is TableResult:
        return {"columns": [asdict(item) for item in value.columns], "rows": [list(row) for row in value.rows]}
    if type(value) is ScalarResult:
        return {"value": value.value, "unit": value.unit, "uncertainty": value.uncertainty}
    raise ValueError("Unknown scientific payload type.")


def _encode_reference_lines(value: ReferenceLines) -> dict[str, object]:
    return {
        "key": asdict(value.key), "name": value.name, "formula": value.formula,
        "bands": [asdict(band) for band in value.bands],
    }


def _encode_archive_payload(value: ArtifactPayload) -> dict[str, object]:
    if type(value) is ReferenceSetResult:
        return {"references": [_encode_reference_lines(reference) for reference in value.references]}
    if type(value) is AcceptedPhasesResult:
        return {"phases": [
            {"reference": _encode_reference_lines(phase.reference), "shift": phase.shift}
            for phase in value.phases
        ]}
    return encode_artifact_payload(value)


def encode_scientific_artifacts(
    values: Iterable[ScientificArtifact], assets: ScientificAssetWriter,
) -> list[dict[str, object]]:
    output = []
    for artifact in validate_artifacts(values):
        checkpoint()
        payload = _encode_archive_payload(artifact.payload)
        if artifact.ref.kind in SCIENTIFIC_ASSET_KINDS:
            content = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
            payload = {"asset": assets.store_scientific_asset(artifact.ref.kind, content)}
        record = {
            "ref": asdict(artifact.ref),
            "title": artifact.title,
            "method": asdict(artifact.method),
            "payload": payload,
            "inputs": [asdict(item) for item in artifact.inputs],
            "parameters": dict(artifact.parameters),
            "source_spectrum_id": artifact.source_spectrum_id,
            "input_digest": artifact.input_digest,
        }
        if artifact.effective_parameters:
            record["effective_parameters"] = dict(artifact.effective_parameters)
        if artifact.input_bindings:
            record["input_bindings"] = {name: asdict(ref) for name, ref in artifact.input_bindings.items()}
        if artifact.run_id is not None:
            record["run_id"] = artifact.run_id
            record["output_name"] = artifact.output_name
        if artifact.diagnostics is not None:
            diagnostics = artifact.diagnostics
            data: dict[str, object] = {}
            if diagnostics.backend is not None:
                data["backend"] = diagnostics.backend
            if diagnostics.backend_version is not None:
                data["backend_version"] = diagnostics.backend_version
            if diagnostics.warnings:
                data["warnings"] = list(diagnostics.warnings)
            record["diagnostics"] = data
        output.append(record)
    return output


def _reference(value: object) -> ArtifactRef:
    data = _object(value, {"kind", "id"}, "reference")
    if not isinstance(data["kind"], str) or data["kind"] not in ARTIFACT_KINDS or not isinstance(data["id"], str):
        raise ValueError("Invalid scientific artifact reference.")
    return ArtifactRef(**data)


def _decode_input_bindings(value: object) -> dict[str, ArtifactRef]:
    if not isinstance(value, dict) or len(value) > MAX_ARTIFACT_INPUT_BINDINGS:
        raise ValueError(f"Scientific artifact input bindings must be an object with at most {MAX_ARTIFACT_INPUT_BINDINGS} roles.")
    return {name: _reference(ref) for name, ref in value.items()}


def decode_artifact_payload(kind: str, value: object) -> ArtifactPayload:
    """Validate JSON-shaped data against one worker-compatible payload kind."""
    if kind == "spectrum":
        data = _object(value, {"x", "y", "x_unit", "y_unit"}, "spectrum")
        return SpectrumResult(SpectrumView(
            tuple(_array(data["x"], MAX_SPECTRUM_POINTS, "x")), tuple(_array(data["y"], MAX_SPECTRUM_POINTS, "y")),
            data["x_unit"], data["y_unit"],
        ))
    if kind == "bands":
        data = _object(value, {"bands", "x_unit", "y_unit"}, "bands")
        bands = tuple(BandView(**_object(item, _BAND_FIELDS, "band")) for item in _array(data["bands"], MAX_BANDS, "bands"))
        return BandsResult(bands, data["x_unit"], data["y_unit"])
    if kind == "table":
        data = _object(value, {"columns", "rows"}, "table")
        columns = _array(data["columns"], MAX_TABLE_COLUMNS, "table columns")
        rows = _array(data["rows"], MAX_TABLE_ROWS, "table rows")
        if len(columns) * len(rows) > MAX_TABLE_CELLS:
            raise ValueError(f"Scientific artifact tables are limited to {MAX_TABLE_CELLS} cells.")
        return TableResult(
            tuple(TableColumn(**_object(item, _COLUMN_FIELDS, "table column")) for item in columns),
            tuple(tuple(_array(row, len(columns), "table row")) for row in rows),
        )
    if kind == "scalar":
        return ScalarResult(**_object(value, {"value", "unit", "uncertainty"}, "scalar"))
    raise ValueError("Unknown scientific artifact kind.")


def _decode_reference_lines(value: object, *, band_limit: int = MAX_BANDS) -> ReferenceLines:
    checkpoint()
    data = _object(value, _REFERENCE_LINES_FIELDS, "reference lines")
    key = ReferenceKey(**_object(data["key"], _REFERENCE_KEY_FIELDS, "reference key"))
    bands = tuple(
        BandView(**_object(item, _BAND_FIELDS, "reference band"))
        for item in _array(data["bands"], band_limit, "reference bands")
    )
    return ReferenceLines(key, data["name"], data["formula"], bands)


def _decode_archive_payload(kind: str, value: object) -> ArtifactPayload:
    if kind == "references":
        data = _object(value, {"references"}, "reference set")
        references = []
        remaining = MAX_REFERENCE_BANDS
        for item in _array(data["references"], MAX_REFERENCES, "references"):
            reference = _decode_reference_lines(item, band_limit=min(remaining, MAX_BANDS))
            references.append(reference)
            remaining -= len(reference.bands)
        return ReferenceSetResult(tuple(references))
    if kind == "accepted_phases":
        data = _object(value, {"phases"}, "accepted phases")
        phases = []
        for item in _array(data["phases"], MAX_ACCEPTED_PHASES, "accepted phases"):
            phase = _object(item, _ACCEPTED_PHASE_FIELDS, "accepted phase")
            phases.append(AcceptedPhaseSnapshot(_decode_reference_lines(phase["reference"]), phase["shift"]))
        return AcceptedPhasesResult(tuple(phases))
    return decode_artifact_payload(kind, value)


def _decode_diagnostics(value: object) -> ArtifactDiagnostics:
    data = _object(value, set(), "diagnostics", optional=_DIAGNOSTIC_FIELDS)
    warnings = _array(data.get("warnings", []), MAX_DIAGNOSTIC_WARNINGS, "warnings")
    return ArtifactDiagnostics(data.get("backend"), data.get("backend_version"), tuple(warnings))


def decode_scientific_artifacts(value: object, assets: ScientificAssetReader) -> tuple[ScientificArtifact, ...]:
    output = []
    payloads: dict[tuple[str, str], ArtifactPayload] = {}
    for index, item in enumerate(_array(value, MAX_SCIENTIFIC_ARTIFACTS, "records")):
        checkpoint()
        try:
            data = _object(item, _ARTIFACT_FIELDS, "record", optional=_OPTIONAL_ARTIFACT_FIELDS | _RUN_FIELDS)
            run_id, output_name = data.get("run_id"), data.get("output_name")
            if _RUN_FIELDS & data.keys() and (type(run_id) is not str or type(output_name) is not str):
                raise ValueError("Scientific artifact run_id and output_name must both be text when supplied.")
            ref = _reference(data["ref"])
            inputs = tuple(_reference(item) for item in _array(data["inputs"], MAX_SCIENTIFIC_ARTIFACTS, "inputs"))
            input_bindings = _decode_input_bindings(data.get("input_bindings", {}))
            if not isinstance(data["parameters"], dict):
                raise ValueError("Parameters must be a named object.")
            effective_parameters = data.get("effective_parameters", {})
            if not isinstance(effective_parameters, dict):
                raise ValueError("Effective parameters must be a named object.")
            diagnostics = _decode_diagnostics(data["diagnostics"]) if "diagnostics" in data else None
            method = MethodRef(**_object(data["method"], _METHOD_FIELDS, "method"))
            raw_payload = data["payload"]
            if ref.kind in SCIENTIFIC_ASSET_KINDS:
                member = _object(raw_payload, {"asset"}, "asset reference")["asset"]
                if not isinstance(member, str):
                    raise ValueError("Invalid scientific artifact asset name.")
                key = (ref.kind, member)
                if key not in payloads:
                    content = assets.load_scientific_asset(ref.kind, member)
                    payloads[key] = _decode_archive_payload(
                        ref.kind, json.loads(content.decode("utf-8"), object_pairs_hook=_unique_pairs),
                    )
                payload = payloads[key]
            else:
                payload = decode_artifact_payload(ref.kind, raw_payload)
            output.append(ScientificArtifact(
                ref=ref, title=data["title"], method=method, payload=payload, inputs=inputs,
                parameters=cast(dict[str, Scalar], data["parameters"]),
                source_spectrum_id=data["source_spectrum_id"], input_digest=data["input_digest"],
                effective_parameters=effective_parameters, diagnostics=diagnostics,
                input_bindings=input_bindings, run_id=run_id, output_name=output_name,
            ))
        except (ValueError, TypeError, RecursionError, OverflowError) as exc:
            raise ValueError(f"Invalid scientific artifact at index {index}: {exc}") from exc
    return validate_artifacts(output)
