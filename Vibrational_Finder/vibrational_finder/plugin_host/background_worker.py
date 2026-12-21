"""Standalone child script for one verified numerical entrypoint snapshot.

Launched by absolute path with Python isolated mode. This file depends only
on the standard library and deliberately does not import the host package.
"""

from __future__ import annotations

import inspect
import json
import keyword
import os
from pathlib import Path
import re
import sys
from types import ModuleType


# Keep the wire limits and version synchronized with background_runner.py.
_PROTOCOL = 1
_MAX_MESSAGE_BYTES = 2 * 1024 * 1024
_MAX_POINTS = 32_768
_MAX_BUNDLE_METHODS = 16
_MAX_MATCH_CARDS = 32
_MAX_MATCH_REFERENCE_BANDS = 256
_MAX_MATCH_OBSERVED_BANDS = 1_000
_REQUEST_ID = re.compile(r"[0-9a-f]{32}")
_ENTRYPOINT = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
_SLOT_ENTRYPOINT = {"processing.baseline": "estimate", "processing.smoothing": "smooth", "processing.band_detection": "detect"}
_RESPONSE_FIELD = {
    "estimate": "estimate", "smooth": "smoothing", "detect": "detection", "match": "match_result",
    "custom": "custom_result",
}
_ACTIONS = {
    "estimate": "estimate the background", "smooth": "smooth the spectrum", "detect": "detect bands",
    "match": "score the supplied Match references", "custom": "run the custom analysis",
}
_ARTIFACT_KINDS = {"spectrum", "bands", "scalar", "table"}
# The isolated child deliberately cannot import the host's custom_analysis module.
_MAX_CUSTOM_INPUTS = 8
_CUSTOM_INPUT_NAME = re.compile(r"[a-z][a-z0-9_]{0,47}")


def _encode_reply(response: object, limit: int = _MAX_MESSAGE_BYTES) -> bytearray:
    result = bytearray()
    for token in json.JSONEncoder(ensure_ascii=True, separators=(",", ":"), allow_nan=False).iterencode(response):
        if len(result) + len(token) > limit:
            raise ValueError("Worker response exceeds its size limit.")
        result.extend(token.encode("ascii"))
    return result


def _import_module() -> dict:
    snapshot = Path("entrypoint.py").absolute()
    source = snapshot.read_bytes()
    if not source:
        raise ValueError("The verified entrypoint is empty.")
    module = ModuleType("raman_background_entrypoint")
    module.__file__ = str(snapshot)
    sys.modules[module.__name__] = module
    exec(compile(source, str(snapshot), "exec", dont_inherit=True), module.__dict__)
    return module.__dict__


def _calculator(namespace: dict, entrypoint: str, *, unary: bool = False):
    calculate = namespace.get(entrypoint)
    if not callable(calculate):
        raise ValueError(f"The background entrypoint must define a callable {entrypoint}.")
    try:
        inspect.signature(calculate).bind(*(({},) if unary else ({}, {})))
        callables = (calculate, getattr(calculate, "__call__", None))
        if any(predicate(function) for function in callables for predicate in (
            inspect.iscoroutinefunction, inspect.isgeneratorfunction, inspect.isasyncgenfunction,
        )):
            raise TypeError("Asynchronous and generator functions do not return a synchronous numerical result.")
    except (Exception, SystemExit) as exc:
        signature = "request" if unary else "spectrum, parameters"
        raise ValueError(f"Use a synchronous {entrypoint}({signature}) entrypoint.") from exc
    return calculate


def _run_request(request: dict, envelope: dict, entrypoint: str) -> dict:
    operation = request["operation"]
    try:
        namespace = _import_module()
    except (Exception, SystemExit):
        return {**envelope, "ok": False, "error": f"Could not import the background {entrypoint} entrypoint."}
    try:
        calculate = _calculator(namespace, entrypoint, unary=operation in {"match", "custom", "probe_custom"})
    except ValueError as exc:
        return {**envelope, "ok": False, "error": str(exc)}
    if operation in {"probe", "probe_custom"}:
        return {**envelope, "ok": True}
    try:
        if operation in {"match", "custom"}:
            result = calculate(request["request"])
        else:
            result = calculate(request["spectrum"], request["parameters"])
    except (Exception, SystemExit):
        action = _ACTIONS[operation]
        message = (f"The external method failed to {action}." if "entrypoint" not in request
                   else f"Method {entrypoint} failed to {action}.")
        return {**envelope, "ok": False, "error": message}
    return {**envelope, "ok": True, _RESPONSE_FIELD[operation]: result}


def _run_bundle(request: dict, envelope: dict) -> bytearray:
    def error(message: str) -> bytearray:
        return _encode_reply({**envelope, "ok": False, "error": message})

    try:
        namespace = _import_module()
    except (Exception, SystemExit):
        return error("Could not import the numerical method bundle.")
    methods = request["methods"]
    try:
        calculate = [_calculator(namespace, method["entrypoint"]) for method in methods]
    except ValueError as exc:
        return error(str(exc))

    # Encode each result immediately before invoking the next method. This
    # snapshots shared mutable return values and retains only bounded output.
    spectrum = request["spectrum"]
    reply = _encode_reply({**envelope, "ok": True})
    reply.pop()
    reply.extend(b',"results":[')
    for index, (method, function) in enumerate(zip(methods, calculate)):
        name = method["entrypoint"]
        view = {**spectrum, "x": spectrum["x"].copy(), "y": spectrum["y"].copy()}
        try:
            result = function(view, method["parameters"])
        except (Exception, SystemExit):
            return error(f"Bundled method {name} failed on the synthetic spectrum.")
        if index:
            reply.extend(b",")
        try:
            reply.extend(_encode_reply(result, _MAX_MESSAGE_BYTES - len(reply) - len(b"]}")))
        except (ValueError, TypeError, RecursionError):
            return error(f"Bundled method {name} returned a result that is invalid or too large.")
    reply.extend(b"]}")
    return reply


def _valid_entrypoint(name: object) -> bool:
    return isinstance(name, str) and _ENTRYPOINT.fullmatch(name) is not None and not keyword.iskeyword(name)


def _valid_bundle_methods(methods: object) -> bool:
    if not isinstance(methods, list) or not 1 <= len(methods) <= _MAX_BUNDLE_METHODS:
        return False
    names = set()
    for method in methods:
        if (not isinstance(method, dict) or method.keys() != {"slot", "entrypoint", "parameters"}
                or not isinstance(method["slot"], str) or method["slot"] not in _SLOT_ENTRYPOINT
                or not isinstance(method["parameters"], dict) or not _valid_entrypoint(method["entrypoint"])
                or method["entrypoint"] in names):
            return False
        names.add(method["entrypoint"])
    return True


def _valid_spectrum(spectrum: object) -> bool:
    return (isinstance(spectrum, dict) and spectrum.keys() == {"x", "y", "x_unit", "y_unit"}
            and isinstance(spectrum["x"], list) and isinstance(spectrum["y"], list)
            and 1 <= len(spectrum["x"]) == len(spectrum["y"]) <= _MAX_POINTS
            and isinstance(spectrum["x_unit"], str) and isinstance(spectrum["y_unit"], str))


def _valid_match_request(request: object) -> bool:
    if (not isinstance(request, dict) or request.keys() != {"observed", "observed_bands", "references", "parameters"}
            or not _valid_spectrum(request["observed"]) or not isinstance(request["parameters"], dict)):
        return False
    observed_bands = request["observed_bands"]
    if observed_bands is not None and (
        not isinstance(observed_bands, list) or len(observed_bands) > _MAX_MATCH_OBSERVED_BANDS
    ):
        return False
    cards = request["references"]
    return isinstance(cards, list) and len(cards) <= _MAX_MATCH_CARDS and all(
        isinstance(card, dict) and card.keys() == {"source_id", "entry_id", "name", "formula", "bands"}
        and isinstance(card["bands"], list) and len(card["bands"]) <= _MAX_MATCH_REFERENCE_BANDS
        for card in cards
    )


def _valid_custom_input(supplied: object) -> bool:
    return (isinstance(supplied, dict) and supplied.keys() == {"kind", "payload"}
            and isinstance(supplied["kind"], str) and supplied["kind"] in _ARTIFACT_KINDS
            and isinstance(supplied["payload"], dict))


def _valid_custom_request(request: object) -> bool:
    if not isinstance(request, dict) or not isinstance(request.get("parameters"), dict):
        return False
    if request.keys() == {"input", "parameters"}:
        return _valid_custom_input(request["input"])
    if request.keys() != {"inputs", "parameters"}:
        return False
    inputs = request["inputs"]
    return isinstance(inputs, dict) and 1 <= len(inputs) <= _MAX_CUSTOM_INPUTS and all(
        _CUSTOM_INPUT_NAME.fullmatch(name) is not None and _valid_custom_input(value)
        for name, value in inputs.items()
    )


def main() -> int:
    body = sys.stdin.buffer.read(_MAX_MESSAGE_BYTES + 1)
    if not body or len(body) > _MAX_MESSAGE_BYTES:
        return 1
    try:
        request = json.loads(body.decode("utf-8"))
        if (not isinstance(request, dict) or type(request.get("protocol")) is not int
                or request["protocol"] != _PROTOCOL or not isinstance(request.get("request_id"), str)
                or not _REQUEST_ID.fullmatch(request["request_id"])):
            return 1
        fields = {"protocol", "request_id", "operation"}
        operation = request.get("operation")
        if not isinstance(operation, str):
            return 1
        if operation == "probe":
            slot = request.get("slot", "processing.baseline")
            if (request.keys() - (fields | {"slot"}) or not isinstance(slot, str)
                    or slot not in _SLOT_ENTRYPOINT):
                return 1
            entrypoint = _SLOT_ENTRYPOINT[slot]
        elif operation in {"probe_custom", "custom"}:
            required = fields | {"entrypoint"} | ({"request"} if operation == "custom" else set())
            if request.keys() != required or not _valid_entrypoint(request["entrypoint"]):
                return 1
            if operation == "custom" and not _valid_custom_request(request["request"]):
                return 1
            entrypoint = request["entrypoint"]
        elif operation == "match":
            required = fields | {"request"}
            if request.keys() not in (required, required | {"entrypoint"}) or not _valid_match_request(request["request"]):
                return 1
            entrypoint = request.get("entrypoint", "score_match")
            if not _valid_entrypoint(entrypoint):
                return 1
        elif operation in _RESPONSE_FIELD:
            required = fields | {"spectrum", "parameters"}
            if (request.keys() not in (required, required | {"entrypoint"})
                    or not isinstance(request["parameters"], dict) or not _valid_spectrum(request["spectrum"])):
                return 1
            entrypoint = request.get("entrypoint", operation)
            if not _valid_entrypoint(entrypoint):
                return 1
        elif operation == "probe_bundle":
            if (request.keys() != fields | {"methods", "spectrum"} or not _valid_bundle_methods(request["methods"])
                    or not _valid_spectrum(request["spectrum"])):
                return 1
        else:
            return 1
    except (ValueError, RecursionError):
        return 1

    envelope = {"protocol": _PROTOCOL, "request_id": request["request_id"]}
    # Redirect stdout, including native-library logging. Only the duplicate
    # descriptor held by this script is used for the bounded JSON reply.
    with os.fdopen(os.dup(sys.stdout.fileno()), "wb") as channel:
        with open(os.devnull, "wb") as discard:
            os.dup2(discard.fileno(), sys.stdout.fileno())
        if operation == "probe_bundle":
            reply = _run_bundle(request, envelope)
        else:
            response = _run_request(request, envelope, entrypoint)
            try:
                reply = _encode_reply(response)
            except (ValueError, TypeError, RecursionError):
                reply = _encode_reply({
                    **envelope, "ok": False, "error": "The background worker result is invalid or too large.",
                })
        channel.write(reply)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
