"""Publish descriptions of available Raman methods, not executable bindings."""

from __future__ import annotations

from dataclasses import asdict
from functools import cache
import json

from vibrational_finder.core.scientific_core_runtime import require_scientific_core
from vibrational_finder.core.scientific_options import ARPLS_LOG10_LAMBDA, ARPLS_METHOD
from vibrational_finder.plugin_api.artifacts import (
    MAX_ACCEPTED_PHASES, MAX_BANDS, MAX_REFERENCES, MAX_SPECTRUM_POINTS,
    MAX_TABLE_COLUMNS, MAX_TABLE_ROWS, MAX_TEXT_CELL_CHARS,
)
from vibrational_finder.plugin_api.background import ParameterSpec
from vibrational_finder.plugin_api.workflow import MethodDescriptor, PipelinePort
from vibrational_finder.plugin_host.pipeline_transform import NATIVE_NORMALIZATION


_DIALECT = "https://json-schema.org/draft/2020-12/schema"
_SCHEMA_VERSION = 1
_NUMBER = {"type": "number"}
_TEXT = {"type": "string"}
_UNIT = {"type": "string", "maxLength": 128}
_NONNEGATIVE_OR_NULL = {"type": ["number", "null"], "minimum": 0}


def _object(**fields: dict) -> dict:
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def _array(items: dict, maximum: int, minimum: int = 0) -> dict:
    return {"type": "array", "items": items, "minItems": minimum, "maxItems": maximum}


_BAND = _object(
    position=_NUMBER, intensity={"type": ["number", "null"]}, width=_NONNEGATIVE_OR_NULL,
    mode={"type": ["string", "null"]}, vibration={"type": ["string", "null"]},
    uncertainty=_NONNEGATIVE_OR_NULL, prominence=_NONNEGATIVE_OR_NULL,
    confidence={**_NONNEGATIVE_OR_NULL, "maximum": 1},
)
_REFERENCE = _object(
    key=_object(source_id=_TEXT, entry_id=_TEXT), name=_TEXT, formula=_TEXT,
    bands=_array(_BAND, MAX_BANDS, 1),
)
_COLUMN = _object(key=_TEXT, label=_TEXT, kind={"enum": ["number", "text", "boolean"]}, unit=_UNIT)
_ARTIFACT_SCHEMAS = {
    "spectrum": (
        "Paired Raman spectrum coordinates. Raman checks equal array lengths separately.",
        _object(x=_array(_NUMBER, MAX_SPECTRUM_POINTS, 1), y=_array(_NUMBER, MAX_SPECTRUM_POINTS, 1),
                x_unit=_UNIT, y_unit=_UNIT),
    ),
    "bands": ("Measured bands and their axis units.", _object(bands=_array(_BAND, MAX_BANDS), x_unit=_UNIT, y_unit=_UNIT)),
    "references": ("Ordered reference cards with unshifted lines in cm⁻¹, without profiles.",
                   _object(references=_array(_REFERENCE, MAX_REFERENCES))),
    "accepted_phases": ("Explicitly accepted line-only references with shifts in cm⁻¹.",
                        _object(phases=_array(_object(reference=_REFERENCE, shift=_NUMBER), MAX_ACCEPTED_PHASES))),
    "scalar": ("One finite value; an unknown uncertainty is null.",
               _object(value=_NUMBER, unit=_UNIT, uncertainty=_NONNEGATIVE_OR_NULL)),
    "table": ("Typed columns and rows. Raman checks each row against its columns and limits total cells.",
              _object(columns=_array(_COLUMN, MAX_TABLE_COLUMNS, 1),
                      rows=_array(_array({"type": ["number", "string", "boolean", "null"],
                                          "maxLength": MAX_TEXT_CELL_CHARS}, MAX_TABLE_COLUMNS, 1), MAX_TABLE_ROWS))),
}


def _type_id(kind: str) -> str:
    return f"raman.artifact.{kind.replace('_', '-')}"


@cache
def _schema_registry():
    require_scientific_core()
    from scientific_core import SchemaRef
    from scientific_core.schema import SchemaDescriptor, SchemaRegistry, SchemaStructure

    registry = SchemaRegistry()
    for kind, (description, shape) in _ARTIFACT_SCHEMAS.items():
        structure = SchemaStructure("json-schema", json.dumps({"$schema": _DIALECT, **shape}, allow_nan=False))
        registry.register(SchemaDescriptor(SchemaRef(_type_id(kind), _SCHEMA_VERSION), description, "json", structure))
    return registry


def register_artifact_schema(registry, kind: str):
    """Use the exact published declaration in an executing Core session."""
    catalog = _schema_registry()
    from scientific_core import SchemaRef

    ref = SchemaRef(_type_id(kind), _SCHEMA_VERSION)
    registry.register(catalog.get(ref))
    return ref


def _port(port: PipelinePort) -> dict:
    return {"name": port.name, "artifact_kind": port.artifact_kind,
            "schema": {"type_id": _type_id(port.artifact_kind), "version": _SCHEMA_VERSION}}


def _numeric_spec(spec: ParameterSpec) -> dict:
    number = int if spec.kind == "integer" else float
    return {
        "id": spec.id, "label": spec.label, "kind": spec.kind, "default": number(spec.default),
        "minimum": number(spec.minimum), "maximum": number(spec.maximum), "step": number(spec.step),
        "odd_only": spec.odd_only,
    }


def _numeric_property(spec: dict) -> dict:
    result = {"type": spec["kind"], "title": spec["label"], "default": spec["default"],
              "minimum": spec["minimum"], "maximum": spec["maximum"]}
    if spec["odd_only"]:
        result["not"] = {"multipleOf": 2}
    return result


_SCALAR_TYPES = {bool: "boolean", int: "integer", float: "number", str: "string"}


def _parameters(method: MethodDescriptor, declared: list[dict] | None) -> dict:
    properties = {name: {"type": _SCALAR_TYPES[type(value)], "default": value}
                  for name, value in method.default_parameters.items()}
    coverage = "known_fields"
    if declared is not None:
        properties.update((spec["id"], _numeric_property(spec)) for spec in declared)
        coverage = "provider_and_defaults"
    elif method.method == ARPLS_METHOD:
        manual = _numeric_property(_numeric_spec(ARPLS_LOG10_LAMBDA))
        manual.pop("default")  # no explicit value selects Auto, not the manual UI default
        manual["description"] = "Omit to select automatic arPLS smoothness."
        properties["log10_lambda"] = manual
        coverage = "method_fields"
    elif method.method == NATIVE_NORMALIZATION:
        coverage = "method_fields"
    return {
        "format": "json-schema", "coverage": coverage,
        "document": {"$schema": _DIALECT, "type": "object", "properties": properties,
                     "additionalProperties": coverage != "method_fields"},
    }


def build_method_catalog(methods: tuple[MethodDescriptor, ...]) -> dict[str, object]:
    """Project an already filtered discovery result; never resolve or run a method."""
    entries = []
    schema_ids = set()
    for method in methods:
        inputs, outputs = [_port(p) for p in method.inputs], [_port(p) for p in method.outputs]
        schema_ids.update(_type_id(p.artifact_kind) for p in (*method.inputs, *method.outputs))
        declared = method.provider_parameter_specs
        specs = None if declared is None else [_numeric_spec(spec) for spec in declared]
        entries.append({
            "slot": method.slot, "method": asdict(method.method), "label": method.label,
            "inputs": inputs, "outputs": outputs, "runtime_id": method.runtime_id,
            "defaults": dict(method.default_parameters), "provider_parameter_specs": specs,
            "parameter_schema": _parameters(method, specs),
        })
    schemas = [entry for entry in _schema_registry().catalog() if entry["type_id"] in schema_ids] if schema_ids else []
    return {"format": "raman.method-catalog", "version": 1, "methods": entries, "schemas": schemas}
