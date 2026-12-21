"""Strict JSON for a local, data-only workflow definition.

Reading a recipe does not resolve, install, approve or execute any method.
The runtime checks pinned identities, permissions and real slot port types.
"""

from __future__ import annotations

from dataclasses import asdict, fields
import json
from pathlib import Path
import re

from vibrational_finder.plugin_api.analysis import GAIN_SLOT, MATCH_SLOT
from vibrational_finder.plugin_api.artifacts import ARTIFACT_KINDS, _check_method, validate_artifact_parameters
from vibrational_finder.plugin_api.background import BASELINE_SLOT, MethodRef
from vibrational_finder.plugin_api.custom_analysis import CUSTOM_SLOT
from vibrational_finder.plugin_api.processing import BAND_DETECTION_SLOT, SMOOTHING_SLOT, TRANSFORM_SLOT
from vibrational_finder.plugin_api.workflow import (
    PipelineBinding, PipelineDefinition, PipelineInput, PipelinePort, PipelineStep, StepOutput,
)


WORKFLOW_FORMAT = "raman-workflow"
WORKFLOW_FORMAT_VERSION = 1
MAX_WORKFLOW_RECIPE_BYTES = 128 * 1024
_MAX_STEPS = 16
_MAX_PORTS = 8
_NAME = re.compile(r"[a-z][a-z0-9_]{0,47}")
_RECIPE_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,119}")
_SLOTS = frozenset({BASELINE_SLOT, SMOOTHING_SLOT, BAND_DETECTION_SLOT, TRANSFORM_SLOT, CUSTOM_SLOT, MATCH_SLOT, GAIN_SLOT})
_METHOD_FIELDS = {item.name for item in fields(MethodRef)}


def _object(value: object, keys: set[str], context: str) -> dict:
    if not isinstance(value, dict) or value.keys() != keys:
        raise ValueError(f"{context} needs exactly these fields: {', '.join(sorted(keys))}.")
    return value


def _array(value: object, context: str, *, minimum: int = 0, maximum: int = _MAX_PORTS) -> list:
    if not isinstance(value, list) or not minimum <= len(value) <= maximum:
        raise ValueError(f"{context} must be an array of {minimum}–{maximum} items.")
    return value


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate object key in workflow recipe.")
        result[key] = value
    return result


def _nonfinite(_constant: str) -> None:
    raise ValueError("Workflow JSON cannot contain non-finite numbers.")


def _identifier(value: object, context: str, pattern: re.Pattern[str] = _NAME) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError(f"{context} needs a stable identifier.")
    return value


def _ports(value: object, context: str, *, minimum: int = 0) -> tuple[PipelinePort, ...]:
    ports = []
    used = set()
    for item in _array(value, context, minimum=minimum):
        data = _object(item, {"name", "artifact_kind"}, context)
        name = _identifier(data["name"], context)
        kind = data["artifact_kind"]
        if not isinstance(kind, str) or kind not in ARTIFACT_KINDS:
            raise ValueError(f"{context} has an unsupported scientific artifact kind.")
        if name in used:
            raise ValueError(f"{context} needs unique port names.")
        used.add(name)
        ports.append(PipelinePort(name, kind))
    return tuple(ports)


def _bindings(
    value: object, context: str, inputs: set[str], upstream: dict[str, set[str]], *, minimum: int = 0,
) -> tuple[PipelineBinding, ...]:
    bindings = []
    used = set()
    for item in _array(value, context, minimum=minimum):
        data = _object(item, {"name", "source"}, context)
        name = _identifier(data["name"], context)
        if name in used:
            raise ValueError(f"{context} needs unique port names.")
        used.add(name)
        raw_source = data["source"]
        is_step_output = isinstance(raw_source, dict) and "step_id" in raw_source
        source = _object(raw_source, {"name", "step_id"} if is_step_output else {"name"}, f"{context} source")
        origin = _identifier(source["name"], f"{context} source")
        binding_source: PipelineInput | StepOutput
        if is_step_output:
            step_id = _identifier(source["step_id"], f"{context} source step")
            source_names = upstream.get(step_id)
            if source_names is None or origin not in source_names:
                raise ValueError(f"{context} must reference a declared output of an earlier step.")
            binding_source = StepOutput(step_id, origin)
        else:
            if origin not in inputs:
                raise ValueError(f"{context} must reference a declared workflow input.")
            binding_source = PipelineInput(origin)
        bindings.append(PipelineBinding(name, binding_source))
    return tuple(bindings)


def _definition(value: object) -> PipelineDefinition:
    data = _object(value, {"format", "format_version", "id", "label", "inputs", "steps", "outputs"}, "Workflow recipe")
    if (data["format"] != WORKFLOW_FORMAT or type(data["format_version"]) is not int
            or data["format_version"] != WORKFLOW_FORMAT_VERSION):
        raise ValueError("Unsupported workflow recipe format or version.")
    ident = _identifier(data["id"], "Workflow recipe ID", _RECIPE_ID)
    label = data["label"]
    if not isinstance(label, str) or len(label) > 120 or not label.strip() or not label.isprintable():
        raise ValueError("Workflow label must be printable text, up to 120 characters.")
    ports = _ports(data["inputs"], "Workflow inputs")
    inputs = {port.name for port in ports}
    upstream: dict[str, set[str]] = {}
    steps = []
    for item in _array(data["steps"], "Workflow steps", minimum=1, maximum=_MAX_STEPS):
        step = _object(item, {"id", "slot", "method", "parameters", "inputs", "outputs"}, "Workflow step")
        step_id = _identifier(step["id"], "Workflow step ID")
        if step_id in upstream:
            raise ValueError("Workflow step IDs must be unique.")
        slot = step["slot"]
        if not isinstance(slot, str) or slot not in _SLOTS:
            raise ValueError(f"Workflow step {step_id} has an unsupported slot.")
        method = MethodRef(**_object(step["method"], _METHOD_FIELDS, f"Workflow step {step_id} method"))
        _check_method(method)
        if not isinstance(step["parameters"], dict):
            raise ValueError(f"Workflow step {step_id} parameters must be an object.")
        parameters = validate_artifact_parameters(step["parameters"])
        bindings = _bindings(step["inputs"], f"Workflow step {step_id} inputs", inputs, upstream)
        outputs = _ports(step["outputs"], f"Workflow step {step_id} outputs", minimum=1)
        steps.append(PipelineStep(step_id, slot, method, parameters, bindings, outputs))
        upstream[step_id] = {port.name for port in outputs}
    exports = _bindings(data["outputs"], "Workflow outputs", inputs, upstream, minimum=1)
    return PipelineDefinition(ident, label, ports, tuple(steps), exports)


def decode_workflow_recipe(content: bytes) -> PipelineDefinition:
    """Parse bounded, strict UTF-8 JSON into a detached pipeline definition."""
    if len(content) > MAX_WORKFLOW_RECIPE_BYTES:
        raise ValueError(f"Workflow recipe exceeds {MAX_WORKFLOW_RECIPE_BYTES} bytes.")
    try:
        value = json.loads(content.decode("utf-8"), object_pairs_hook=_unique_pairs, parse_constant=_nonfinite)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"Invalid workflow JSON: {exc}") from exc
    return _definition(value)


def read_workflow_recipe(path: Path) -> PipelineDefinition:
    """Read one explicitly selected regular local file, never referenced files."""
    path = Path(path)
    if not path.is_file():
        raise OSError("Select a regular local workflow JSON file.")
    with path.open("rb") as file:
        return decode_workflow_recipe(file.read(MAX_WORKFLOW_RECIPE_BYTES + 1))


def encode_workflow_recipe(definition: PipelineDefinition) -> bytes:
    """Serialize a definition to deterministic, validated UTF-8 JSON."""
    value = {
        "format": WORKFLOW_FORMAT,
        "format_version": WORKFLOW_FORMAT_VERSION,
        "id": definition.id,
        "label": definition.label,
        "inputs": [asdict(port) for port in definition.inputs],
        "steps": [{
            "id": step.id,
            "slot": step.slot,
            "method": asdict(step.method),
            "parameters": dict(step.parameters),
            "inputs": [asdict(binding) for binding in step.inputs],
            "outputs": [asdict(port) for port in step.outputs],
        } for step in definition.steps],
        "outputs": [asdict(binding) for binding in definition.outputs],
    }
    _definition(value)
    content = (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
    if len(content) > MAX_WORKFLOW_RECIPE_BYTES:
        raise ValueError(f"Workflow recipe exceeds {MAX_WORKFLOW_RECIPE_BYTES} bytes.")
    return content
