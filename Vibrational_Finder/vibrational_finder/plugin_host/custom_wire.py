"""Bridge detached artifact payloads and the one-argument custom worker protocol."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from vibrational_finder.io.scientific_artifact_codec import decode_artifact_payload, encode_artifact_payload
from vibrational_finder.plugin_api.artifacts import (
    ArtifactDiagnostics, ArtifactPayload, BandsResult, ScalarResult, SpectrumResult, TableResult,
    validate_artifact_parameters,
)
from vibrational_finder.plugin_api.common import Parameters


_PAYLOAD_TYPES = {"spectrum": SpectrumResult, "bands": BandsResult, "scalar": ScalarResult, "table": TableResult}
_RESULT_REQUIRED = {"kind", "payload"}
_RESULT_OPTIONAL = {"effective_parameters", "diagnostics"}
_DIAGNOSTIC_FIELDS = {"backend", "backend_version", "warnings"}


@dataclass(frozen=True, slots=True)
class CustomWorkerResult:
    payload: ArtifactPayload
    effective_parameters: Parameters = field(default_factory=dict)
    diagnostics: ArtifactDiagnostics | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "effective_parameters", validate_artifact_parameters(self.effective_parameters))


@dataclass(frozen=True, slots=True)
class CustomWorkerOutputs:
    """The validated outputs and shared metadata from a single transform call."""

    outputs: Mapping[str, ArtifactPayload]
    effective_parameters: Parameters = field(default_factory=dict)
    diagnostics: ArtifactDiagnostics | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "outputs", MappingProxyType(dict(self.outputs)))
        object.__setattr__(self, "effective_parameters", validate_artifact_parameters(self.effective_parameters))


def encode_custom_request(
    payload: ArtifactPayload, parameters: Parameters, *, input_kind: str, output_kind: str,
) -> dict:
    _check_output_kind(output_kind)
    return {
        "input": _encode_input(payload, input_kind),
        "parameters": dict(validate_artifact_parameters(parameters)),
    }


def _encode_input(payload: ArtifactPayload, input_kind: str) -> dict:
    if not isinstance(input_kind, str) or type(payload) is not _PAYLOAD_TYPES.get(input_kind):
        raise ValueError("The custom analysis input does not match the declared artifact kind.")
    return {"kind": input_kind, "payload": encode_artifact_payload(payload)}


def _check_output_kind(output_kind: str) -> None:
    if not isinstance(output_kind, str) or output_kind not in _PAYLOAD_TYPES:
        raise ValueError("The custom analysis output artifact kind is unsupported.")


def encode_custom_named_request(
    payloads: Mapping[str, ArtifactPayload], parameters: Parameters, *,
    input_kinds: Mapping[str, str], output_kind: str,
) -> dict:
    return _encode_custom_named_request(payloads, parameters, input_kinds=input_kinds, output_kinds=(output_kind,))


def encode_custom_outputs_request(
    payloads: Mapping[str, ArtifactPayload], parameters: Parameters, *,
    input_kinds: Mapping[str, str], output_kinds: Mapping[str, str],
) -> tuple[dict, dict[str, str]]:
    from vibrational_finder.plugin_api.custom_analysis import CUSTOM_OUTPUT_NAME, MAX_CUSTOM_OUTPUTS

    if not isinstance(output_kinds, Mapping):
        raise ValueError("Custom analysis output kinds must be a named map.")
    if not 1 <= len(output_kinds) <= MAX_CUSTOM_OUTPUTS:
        raise ValueError(f"Custom analysis requires 1 to {MAX_CUSTOM_OUTPUTS} named outputs.")
    expected_outputs = dict(output_kinds)
    if any(not isinstance(name, str) or not CUSTOM_OUTPUT_NAME.fullmatch(name) for name in expected_outputs):
        raise ValueError("Custom analysis output names must be lowercase ASCII identifiers of at most 48 characters.")
    request = _encode_custom_named_request(
        payloads, parameters, input_kinds=input_kinds, output_kinds=expected_outputs.values(),
    )
    return request, expected_outputs


def _encode_custom_named_request(
    payloads: Mapping[str, ArtifactPayload], parameters: Parameters, *,
    input_kinds: Mapping[str, str], output_kinds: Iterable[str],
) -> dict:
    from vibrational_finder.plugin_api.custom_analysis import CUSTOM_INPUT_NAME, MAX_CUSTOM_INPUTS

    if not isinstance(payloads, Mapping) or not isinstance(input_kinds, Mapping):
        raise ValueError("Custom analysis inputs and kinds must be named maps.")
    if not 1 <= len(payloads) <= MAX_CUSTOM_INPUTS or not 1 <= len(input_kinds) <= MAX_CUSTOM_INPUTS:
        raise ValueError(f"Custom analysis requires 1 to {MAX_CUSTOM_INPUTS} named inputs.")
    if any(not isinstance(name, str) or not CUSTOM_INPUT_NAME.fullmatch(name) for name in input_kinds):
        raise ValueError("Custom analysis input names must be lowercase ASCII identifiers of at most 48 characters.")
    if set(payloads) != set(input_kinds):
        raise ValueError("Custom analysis input names must exactly match the declared inputs.")
    for kind in output_kinds:
        _check_output_kind(kind)
    return {
        "inputs": {name: _encode_input(payloads[name], kind) for name, kind in input_kinds.items()},
        "parameters": dict(validate_artifact_parameters(parameters)),
    }


def _decode_diagnostics(value: object) -> ArtifactDiagnostics:
    if (not isinstance(value, dict) or value.keys() != _DIAGNOSTIC_FIELDS
            or not isinstance(value["warnings"], list)):
        raise ValueError("Custom analysis diagnostics must declare backend, backend_version and warnings.")
    return ArtifactDiagnostics(
        backend=value["backend"], backend_version=value["backend_version"], warnings=value["warnings"],
    )


def decode_custom_result(response: dict, *, output_kind: str) -> CustomWorkerResult:
    if not _RESULT_REQUIRED <= response.keys() or response.keys() - (_RESULT_REQUIRED | _RESULT_OPTIONAL):
        raise ValueError("Custom analysis returned unexpected result fields.")
    if response["kind"] != output_kind:
        raise ValueError("The custom analysis result does not match the declared output artifact kind.")
    diagnostics = _decode_diagnostics(response["diagnostics"]) if "diagnostics" in response else None
    return CustomWorkerResult(
        payload=decode_artifact_payload(output_kind, response["payload"]),
        effective_parameters=response.get("effective_parameters", {}),
        diagnostics=diagnostics,
    )


def decode_custom_outputs(response: dict, *, output_kinds: Mapping[str, str]) -> CustomWorkerOutputs:
    if "outputs" not in response or response.keys() - ({"outputs"} | _RESULT_OPTIONAL):
        raise ValueError("Custom analysis returned unexpected result fields.")
    values = response["outputs"]
    if not isinstance(values, dict) or values.keys() != output_kinds.keys():
        raise ValueError("Custom analysis output names must exactly match the declared outputs.")

    outputs: dict[str, ArtifactPayload] = {}
    for name, kind in output_kinds.items():
        value = values[name]
        if not isinstance(value, dict) or value.keys() != _RESULT_REQUIRED:
            raise ValueError(f"Custom analysis output {name!r} must contain exactly kind and payload.")
        if value["kind"] != kind:
            raise ValueError(f"Custom analysis output {name!r} does not match the declared output artifact kind.")
        try:
            outputs[name] = decode_artifact_payload(kind, value["payload"])
        except ValueError as exc:
            raise ValueError(f"Invalid custom analysis output {name!r}: {exc}") from exc

    diagnostics = _decode_diagnostics(response["diagnostics"]) if "diagnostics" in response else None
    return CustomWorkerOutputs(
        outputs=outputs,
        effective_parameters=response.get("effective_parameters", {}),
        diagnostics=diagnostics,
    )
