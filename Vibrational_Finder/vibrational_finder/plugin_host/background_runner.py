"""Run a verified background entrypoint in a bounded child protocol.

Approval and release selection belong to the caller. A separate process
isolates the numerical job from the host, but it is not an OS sandbox.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import json
import keyword
from math import exp, isfinite
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from time import monotonic, sleep
from typing import TYPE_CHECKING, BinaryIO
from uuid import uuid4

from vibrational_finder.cancellation import JobCancelled
from vibrational_finder.core.task_runtime import wait_for_io
from vibrational_finder.plugin_api.analysis import EvidenceBand, MatchRequest, MatchResult
from vibrational_finder.plugin_api.background import BASELINE_SLOT, BackgroundResult, BaselineEstimate, SpectrumView
from vibrational_finder.plugin_api.common import BandView, Parameters
from vibrational_finder.plugin_api.data import ReferenceCard, ReferenceKey, ReferenceLine
from vibrational_finder.plugin_api.processing import (
    BAND_DETECTION_SLOT, SMOOTHING_SLOT, BandDetectionResult, SmoothingResult,
)
from vibrational_finder.plugin_host.match_wire import (
    MAX_MATCH_CARDS as MAX_MATCH_CARDS,
    MAX_MATCH_REFERENCE_BANDS as MAX_MATCH_REFERENCE_BANDS,
    decode_match_result,
    encode_match_request,
)

if TYPE_CHECKING:
    from vibrational_finder.plugin_api.artifacts import ArtifactPayload
    from vibrational_finder.plugin_host.custom_wire import CustomWorkerOutputs, CustomWorkerResult


MAX_BACKGROUND_MESSAGE_BYTES = 2 * 1024 * 1024
MAX_BACKGROUND_POINTS = 32_768
MAX_DETECTED_BANDS = 1_000
_MAX_BUNDLE_METHODS = 16
_PROTOCOL = 1
_WORKER_PATH = Path(__file__).with_name("background_worker.py").resolve()
_ACTIVE_CHILD = Lock()
_POLL_SECONDS = 0.02
_ENTRYPOINT = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
_SLOT_OPERATION = {BASELINE_SLOT: "estimate", SMOOTHING_SLOT: "smooth", BAND_DETECTION_SLOT: "detect"}
_RESPONSE_FIELD = {
    "probe": None, "probe_bundle": "results", "estimate": "estimate", "smooth": "smoothing", "detect": "detection",
    "match": "match_result", "probe_custom": None, "custom": "custom_result",
}
_RESULT_FIELDS = {
    "estimate": {"baseline", "backend", "backend_version", "effective_parameters", "warnings"},
    "smoothing": {"y", "warnings"},
    "detection": {"bands", "warnings"},
}
_BAND_FIELDS = {"position", "intensity", "width", "mode", "vibration", "uncertainty", "prominence", "confidence"}


class BackgroundWorkerError(RuntimeError):
    """The external background operation did not complete successfully."""


class BackgroundWorkerTimeout(BackgroundWorkerError, TimeoutError):
    """The external background operation exceeded its allotted time."""


def _check_cancelled(cancelled: Callable[[], bool] | None) -> None:
    if cancelled is not None and cancelled():
        raise JobCancelled()


def _request_bytes(request: dict) -> bytes:
    result = bytearray()
    for token in json.JSONEncoder(ensure_ascii=True, separators=(",", ":"), allow_nan=False).iterencode(request):
        if len(result) + len(token) > MAX_BACKGROUND_MESSAGE_BYTES:
            raise ValueError("The background worker request exceeds its size limit.")
        result.extend(token.encode("ascii"))
    return bytes(result)


def _write_request(stream: BinaryIO, request: bytes) -> None:
    with stream:
        try:
            pending = memoryview(request)
            while pending:
                written = stream.write(pending)
                if not written:
                    return
                pending = pending[written:]
        except OSError:
            # A worker may exit before reading the whole request.
            pass


def _read_response(stream: BinaryIO, reply: bytearray, ready: Event) -> None:
    try:
        with stream:
            while len(reply) <= MAX_BACKGROUND_MESSAGE_BYTES:
                chunk = stream.read(min(65_536, MAX_BACKGROUND_MESSAGE_BYTES + 1 - len(reply)))
                if not chunk:
                    return
                reply.extend(chunk)
    except OSError:
        return
    finally:
        ready.set()


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate response fields.")
    return fields


def _nonfinite_constant(_token: str) -> None:
    raise ValueError("Nonfinite response number.")


def _decode_response(reply: bytearray, request_id: str, *, operation: str) -> dict:
    try:
        response = json.loads(reply.decode("utf-8"), object_pairs_hook=_unique_fields, parse_constant=_nonfinite_constant)
    except (ValueError, RecursionError) as exc:
        raise BackgroundWorkerError("The background worker returned malformed JSON.") from exc
    if (not isinstance(response, dict) or type(response.get("protocol")) is not int
            or response["protocol"] != _PROTOCOL or response.get("request_id") != request_id):
        raise BackgroundWorkerError("The background worker returned the wrong protocol or request ID.")
    required = {"protocol", "request_id", "ok"}
    if response.get("ok") is False and response.keys() == required | {"error"}:
        message = response["error"]
        if isinstance(message, str) and 0 < len(message) <= 256:
            raise BackgroundWorkerError(message)
    field = _RESPONSE_FIELD[operation]
    if response.get("ok") is not True or response.keys() != (required if field is None else required | {field}):
        raise BackgroundWorkerError("The background worker returned an invalid response.")
    if field is None:
        return {}
    result = response[field]
    if operation == "probe_bundle":
        if not isinstance(result, list) or not 1 <= len(result) <= _MAX_BUNDLE_METHODS:
            raise BackgroundWorkerError("The background worker returned invalid bundle results.")
        return {field: result}
    if operation == "match":
        if not isinstance(result, dict):
            raise ValueError("The Match scorer did not return a result object.")
        return result
    if operation == "custom":
        if not isinstance(result, dict):
            raise ValueError("The custom analysis did not return a result object.")
        return result
    return _result_fields(field, result)


def _result_fields(field: str, result: object) -> dict:
    if not isinstance(result, dict) or result.keys() - _RESULT_FIELDS[field]:
        label = "baseline estimate" if field == "estimate" else f"{field} result"
        raise ValueError(f"The background worker did not return a valid {label}.")
    return result


def _finite_number(value: object, label: str) -> float:
    if type(value) not in (int, float):
        raise ValueError(f"{label} must be a finite number.")
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError(f"{label} must be a finite number.") from exc
    if not isfinite(number):
        raise ValueError(f"{label} must be a finite number.")
    return number


def _warnings(result: dict) -> tuple[str, ...]:
    messages = result.get("warnings", [])
    if not isinstance(messages, list) or any(not isinstance(message, str) for message in messages):
        raise ValueError("Worker warnings must be a list of messages.")
    return tuple(messages)


def _band_view(value: object, minimum: float, maximum: float) -> BandView:
    if not isinstance(value, dict) or value.keys() - _BAND_FIELDS or "position" not in value:
        raise ValueError("A detected band must declare a position and use supported fields.")
    position = _finite_number(value["position"], "Band position")
    if not minimum <= position <= maximum:
        raise ValueError("Band positions must lie in the input spectrum's range.")
    optional = {}
    for field in ("intensity", "width", "uncertainty", "prominence", "confidence"):
        if (sample := value.get(field)) is not None:
            number = _finite_number(sample, f"Band {field}")
            if field in {"width", "uncertainty", "prominence"} and number < 0:
                raise ValueError(f"Band {field} must be nonnegative.")
            if field == "confidence" and not 0 <= number <= 1:
                raise ValueError("Band confidence must be between zero and one.")
            optional[field] = number
    for field in ("mode", "vibration"):
        if (sample := value.get(field)) is not None:
            if not isinstance(sample, str):
                raise ValueError(f"Band {field} must be text.")
            optional[field] = sample
    return BandView(position=position, **optional)


def _background_result(view: SpectrumView, estimate: dict) -> BackgroundResult:
    baseline = estimate.get("baseline")
    parameters, warnings = estimate.get("effective_parameters", {}), estimate.get("warnings", [])
    if not isinstance(baseline, list) or not isinstance(parameters, dict) or not isinstance(warnings, list):
        raise ValueError("The background worker returned invalid baseline or diagnostic data.")
    return BackgroundResult(view, BaselineEstimate(
        baseline, estimate.get("backend"), estimate.get("backend_version"), parameters, warnings,
    ))


def _smoothing_result(view: SpectrumView, result: dict) -> SmoothingResult:
    ordinates = result.get("y")
    if not isinstance(ordinates, list) or len(ordinates) != len(view.x):
        raise ValueError("Smoothing must return one intensity per input point.")
    return SmoothingResult(tuple(_finite_number(value, "Smoothed intensity") for value in ordinates), _warnings(result))


def _detection_result(view: SpectrumView, result: dict) -> BandDetectionResult:
    values = result.get("bands")
    if not isinstance(values, list) or len(values) > MAX_DETECTED_BANDS:
        raise ValueError(f"Band detection must return a list of at most {MAX_DETECTED_BANDS} bands.")
    minimum, maximum = min(view.x), max(view.x)
    bands = tuple(sorted((_band_view(value, minimum, maximum) for value in values), key=lambda band: band.position))
    if any(left.position == right.position for left, right in zip(bands, bands[1:])):
        raise ValueError("Band detection returned more than one band at the same position.")
    return BandDetectionResult(bands, _warnings(result))


_RESULT_VALIDATOR = {"estimate": _background_result, "smooth": _smoothing_result, "detect": _detection_result}


def _entrypoint_name(name: object) -> str:
    if not isinstance(name, str) or not _ENTRYPOINT.fullmatch(name) or keyword.iskeyword(name):
        raise ValueError("The numerical worker entrypoint must be a public ASCII identifier.")
    return name


def _parameters_payload(parameters: Mapping[str, int | float]) -> dict:
    if not isinstance(parameters, Mapping) or any(
        not isinstance(key, str) or not key or type(value) not in (int, float)
        or (type(value) is float and not isfinite(value))
        for key, value in parameters.items()
    ):
        raise ValueError("The background worker parameters must be named finite numbers.")
    return dict(parameters)


def _spectrum_payload(view: SpectrumView) -> dict:
    return {"x": view.x, "y": view.y, "x_unit": view.x_unit, "y_unit": view.y_unit}


def _synthetic_spectrum() -> SpectrumView:
    x = tuple(100.0 + 5.0 * index for index in range(257))
    y = tuple(0.1 + exp(-((value - 475.0) / 20.0) ** 2) + 0.6 * exp(-((value - 1000.0) / 35.0) ** 2)
              for value in x)
    return SpectrumView(x, y, "cm-1", "a.u.")


class BackgroundRunner:
    """Run at most one external numerical operation at a time in this host."""

    def __init__(self, timeout: float = 20.0) -> None:
        if type(timeout) not in (int, float) or not isfinite(timeout) or timeout <= 0:
            raise ValueError("The background worker timeout must be a positive finite number.")
        self.timeout = float(timeout)

    def probe(
        self, source: bytes, *, slot: str = BASELINE_SLOT, cancelled: Callable[[], bool] | None = None,
    ) -> None:
        """Import the verified entrypoint in a child without evaluating a spectrum."""
        if not isinstance(slot, str) or slot not in _SLOT_OPERATION:
            raise ValueError("Unsupported numerical worker slot.")
        payload = {"operation": "probe"}
        if slot != BASELINE_SLOT:
            payload["slot"] = slot
        self._execute(source, payload, cancelled)

    def probe_bundle(
        self, source: bytes, methods: tuple[tuple[str, str, Mapping[str, int | float]], ...],
        *, cancelled: Callable[[], bool] | None = None,
    ) -> None:
        """Check each export and its result on one synthetic spectrum, not arbitrary inputs."""
        _check_cancelled(cancelled)
        if not isinstance(methods, tuple) or not 1 <= len(methods) <= _MAX_BUNDLE_METHODS:
            raise ValueError(f"A worker bundle requires 1 to {_MAX_BUNDLE_METHODS} methods.")
        declared, names = [], set()
        for method in methods:
            if not isinstance(method, tuple) or len(method) != 3:
                raise ValueError("Each bundled method requires a slot, entrypoint and default parameters.")
            slot, entrypoint, parameters = method
            if not isinstance(slot, str) or slot not in _SLOT_OPERATION:
                raise ValueError("Unsupported numerical worker slot.")
            name = _entrypoint_name(entrypoint)
            if name in names:
                raise ValueError("Bundled numerical method entrypoints must be unique.")
            names.add(name)
            declared.append({"slot": slot, "entrypoint": name, "parameters": _parameters_payload(parameters)})
        view = _synthetic_spectrum()
        results = self._execute(source, {
            "operation": "probe_bundle", "methods": declared, "spectrum": _spectrum_payload(view),
        }, cancelled)["results"]
        if len(results) != len(declared):
            raise BackgroundWorkerError("The background worker did not return every bundled method's result.")
        for method, result in zip(declared, results):
            _check_cancelled(cancelled)
            operation = _SLOT_OPERATION[method["slot"]]
            try:
                _RESULT_VALIDATOR[operation](view, _result_fields(_RESPONSE_FIELD[operation], result))
            except ValueError as exc:
                raise ValueError(f"Bundled method {method['entrypoint']}: {exc}") from exc
        _check_cancelled(cancelled)

    def run(
        self,
        source: bytes,
        view: SpectrumView,
        parameters: Mapping[str, int | float],
        *,
        cancelled: Callable[[], bool] | None = None,
        entrypoint: str | None = None,
    ) -> BackgroundResult:
        result = _background_result(view, self._run_signal("estimate", source, view, parameters, cancelled, entrypoint))
        _check_cancelled(cancelled)
        return result

    def smooth(
        self, source: bytes, view: SpectrumView, parameters: Mapping[str, int | float],
        *, cancelled: Callable[[], bool] | None = None, entrypoint: str | None = None,
    ) -> SmoothingResult:
        """Return finite intensities in the unchanged input sample order and units."""
        smoothed = _smoothing_result(view, self._run_signal("smooth", source, view, parameters, cancelled, entrypoint))
        _check_cancelled(cancelled)
        return smoothed

    def detect(
        self, source: bytes, view: SpectrumView, parameters: Mapping[str, int | float],
        *, cancelled: Callable[[], bool] | None = None, entrypoint: str | None = None,
    ) -> BandDetectionResult:
        """Return unique detected bands sorted by position in the input axis units."""
        detected = _detection_result(view, self._run_signal("detect", source, view, parameters, cancelled, entrypoint))
        _check_cancelled(cancelled)
        return detected

    def match(
        self, source: bytes, request: MatchRequest, *,
        entrypoint: str | None = None, cancelled: Callable[[], bool] | None = None,
    ) -> MatchResult:
        """Score every reference in one detached batch; the host ranks and limits results."""
        _check_cancelled(cancelled)
        detached = encode_match_request(request)
        if len(detached["observed"]["x"]) > MAX_BACKGROUND_POINTS:
            raise ValueError(f"The Match worker supports at most {MAX_BACKGROUND_POINTS} observed points.")
        payload = {"operation": "match", "request": detached}
        if entrypoint is not None:
            payload["entrypoint"] = _entrypoint_name(entrypoint)
        result = decode_match_result(request, self._execute(source, payload, cancelled))
        _check_cancelled(cancelled)
        return result

    def probe_match(
        self, source: bytes, *, entrypoint: str | None = None, parameters: Parameters | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> None:
        """Smoke-check the scorer with synthetic data, not arbitrary future Match inputs."""
        observed = _synthetic_spectrum()
        evidence = tuple(
            EvidenceBand(f"synthetic-{index}", BandView(observed.x[index], observed.y[index], width))
            for index, width in ((75, 35.0), (180, 60.0))
        )
        references = (
            ReferenceCard(ReferenceKey("synthetic", "nearby"), name="Nearby synthetic bands",
                          bands=(ReferenceLine(BandView(475.0, 1.0, 35.0)),
                                 ReferenceLine(BandView(1000.0, 0.6, 60.0)))),
            ReferenceCard(ReferenceKey("synthetic", "distant"), name="Distant synthetic bands",
                          bands=(ReferenceLine(BandView(320.0, 1.0, 25.0)),)),
        )
        request = MatchRequest(observed, references, parameters or {}, observed_bands=evidence)
        self.match(source, request, entrypoint=entrypoint, cancelled=cancelled)

    def probe_custom(
        self, source: bytes, *, entrypoint: str, cancelled: Callable[[], bool] | None = None,
    ) -> None:
        """Check the named callable in a child without inventing user input data."""
        self._execute(source, {"operation": "probe_custom", "entrypoint": _entrypoint_name(entrypoint)}, cancelled)

    def custom(
        self, source: bytes, payload: ArtifactPayload, parameters: Parameters, *, input_kind: str, output_kind: str,
        entrypoint: str, cancelled: Callable[[], bool] | None = None,
    ) -> CustomWorkerResult:
        """Call a named transform on detached data and enforce its declared output kind."""
        from vibrational_finder.plugin_host.custom_wire import encode_custom_request

        _check_cancelled(cancelled)
        name = _entrypoint_name(entrypoint)
        request = encode_custom_request(payload, parameters, input_kind=input_kind, output_kind=output_kind)
        return self._run_custom_request(source, request, name, output_kind, cancelled)

    def custom_named(
        self, source: bytes, payloads: Mapping[str, ArtifactPayload], parameters: Parameters, *,
        input_kinds: Mapping[str, str], output_kind: str, entrypoint: str,
        cancelled: Callable[[], bool] | None = None,
    ) -> CustomWorkerResult:
        """Call a named transform with exactly its declared, detached input artifacts."""
        from vibrational_finder.plugin_host.custom_wire import encode_custom_named_request

        _check_cancelled(cancelled)
        name = _entrypoint_name(entrypoint)
        request = encode_custom_named_request(payloads, parameters, input_kinds=input_kinds, output_kind=output_kind)
        return self._run_custom_request(source, request, name, output_kind, cancelled)

    def custom_outputs(
        self, source: bytes, payloads: Mapping[str, ArtifactPayload], parameters: Parameters, *,
        input_kinds: Mapping[str, str], output_kinds: Mapping[str, str], entrypoint: str,
        cancelled: Callable[[], bool] | None = None,
    ) -> CustomWorkerOutputs:
        """Call one transform and validate every declared output before returning any."""
        from vibrational_finder.plugin_host.custom_wire import decode_custom_outputs, encode_custom_outputs_request

        _check_cancelled(cancelled)
        name = _entrypoint_name(entrypoint)
        request, expected_outputs = encode_custom_outputs_request(
            payloads, parameters, input_kinds=input_kinds, output_kinds=output_kinds,
        )
        result = decode_custom_outputs(self._execute(source, {
            "operation": "custom", "entrypoint": name, "request": request,
        }, cancelled), output_kinds=expected_outputs)
        _check_cancelled(cancelled)
        return result

    def _run_custom_request(
        self, source: bytes, request: dict, name: str, output_kind: str, cancelled: Callable[[], bool] | None,
    ) -> CustomWorkerResult:
        from vibrational_finder.plugin_host.custom_wire import decode_custom_result

        result = decode_custom_result(self._execute(source, {
            "operation": "custom", "entrypoint": name, "request": request,
        }, cancelled), output_kind=output_kind)
        _check_cancelled(cancelled)
        return result

    def _run_signal(
        self, operation: str, source: bytes, view: SpectrumView, parameters: Mapping[str, int | float],
        cancelled: Callable[[], bool] | None, entrypoint: str | None,
    ) -> dict:
        if not isinstance(view, SpectrumView):
            raise ValueError("The background worker requires a detached spectrum.")
        if len(view.x) > MAX_BACKGROUND_POINTS:
            raise ValueError(f"The background worker supports at most {MAX_BACKGROUND_POINTS} points.")
        payload = {
            "operation": operation,
            "spectrum": _spectrum_payload(view),
            "parameters": _parameters_payload(parameters),
        }
        if entrypoint is not None:
            payload["entrypoint"] = _entrypoint_name(entrypoint)
        return self._execute(source, payload, cancelled)

    def _execute(self, source: bytes, payload: dict, cancelled: Callable[[], bool] | None) -> dict:
        _check_cancelled(cancelled)
        if type(source) is not bytes or not source:
            raise ValueError("The verified background entrypoint must be nonempty bytes.")
        request_id = uuid4().hex
        request = _request_bytes({"protocol": _PROTOCOL, "request_id": request_id, **payload})
        if not _ACTIVE_CHILD.acquire(blocking=False):
            raise BackgroundWorkerError("An external background worker is already running.")
        try:
            with TemporaryDirectory(prefix="raman-background-") as temporary:
                folder = Path(temporary)
                (folder / "entrypoint.py").write_bytes(source)
                _check_cancelled(cancelled)
                reply = self._launch(folder, request, cancelled)
                _check_cancelled(cancelled)
                return _decode_response(reply, request_id, operation=payload["operation"])
        finally:
            _ACTIVE_CHILD.release()

    def _launch(self, folder: Path, request: bytes, cancelled: Callable[[], bool] | None) -> bytearray:
        # Numerical dependencies should not spawn their default BLAS thread pool in the child.
        env = os.environ.copy()
        for key in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS"):
            env[key] = "1"
        deadline = monotonic() + self.timeout
        try:
            child = subprocess.Popen(
                [sys.executable, "-I", "-B", str(_WORKER_PATH)],
                cwd=folder, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, bufsize=0,
            )
        except OSError as exc:
            raise BackgroundWorkerError("Could not start the background worker.") from exc

        # Separate pipe pumps work on both Unix and Windows (select on Windows
        # cannot poll pipe handles). No communicate() call can buffer an arbitrary reply.
        reply, ready = bytearray(), Event()
        assert child.stdin is not None and child.stdout is not None
        writer = Thread(target=_write_request, args=(child.stdin, request), daemon=True)
        reader = Thread(target=_read_response, args=(child.stdout, reply, ready), daemon=True)
        try:
            reader.start()
            writer.start()
            while True:
                _check_cancelled(cancelled)
                if ready.is_set() and len(reply) > MAX_BACKGROUND_MESSAGE_BYTES:
                    raise BackgroundWorkerError("The background worker response exceeds its size limit.")
                status = child.poll()
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise BackgroundWorkerTimeout("The background worker timed out.")
                if status is not None and ready.is_set():
                    if status != 0:
                        raise BackgroundWorkerError("The background worker exited without a successful response.")
                    return reply
                if ready.is_set():
                    # The child has closed stdout but may still be shutting down.
                    sleep(min(_POLL_SECONDS, remaining))
                else:
                    wait_for_io(ready, min(_POLL_SECONDS, remaining) if cancelled is not None else remaining)
        finally:
            if child.poll() is None:
                child.kill()
            child.wait()
            # The direct child no longer holds the other end of the pipes.
            for thread in (writer, reader):
                if thread.ident is not None:
                    thread.join(timeout=0.25)
            child.stdin.close()
            child.stdout.close()
