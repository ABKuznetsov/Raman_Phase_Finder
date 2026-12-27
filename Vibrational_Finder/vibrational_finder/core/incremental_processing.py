"""Document-local Scientific Core workflow for immutable native numerical results."""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import sys
from threading import Lock
from typing import TypeVar
from uuid import uuid4
from weakref import finalize

from vibrational_finder.cancellation import checkpoint, current_runtime_checkpoint
from vibrational_finder.core.models import SignalTrace
from vibrational_finder.core.task_runtime import resource_host
from vibrational_finder.core.scientific_core_runtime import CORE_VERSION, require_scientific_core
from vibrational_finder.metadata import APP_VERSION, METHOD_VERSION
from vibrational_finder.plugin_api.background import BASELINE_SLOT, MethodRef, SpectrumView
from vibrational_finder.plugin_api.processing import BAND_DETECTION_SLOT, SMOOTHING_SLOT


_PROJECT = "raman.processing"
_MAX_RESULTS = 96
_MAX_BYTES = 64 * 1024 * 1024
_T = TypeVar("_T")
_fallback = ContextVar("raman_solver_fallback", default=None)


def solver_fallback() -> None:
    """A transient solver failure must not pin the fallback for subsequent runs."""
    if _fallback.get() is not None:
        _fallback.set(True)


def _encode(data) -> bytes:
    return json.dumps(data, sort_keys=True, allow_nan=False, separators=(",", ":")).encode("ascii")


def _fingerprint(data: bytes):
    from scientific_core import ContentFingerprint

    return ContentFingerprint("raw-bytes-v1", sha256(data).hexdigest())


def _environment(slot: str):
    if slot == "intensity_summary":
        # The scalar/table reducer needs only Python and Core.
        return _fingerprint(_encode([APP_VERSION, CORE_VERSION, sys.version]))
    import numpy
    try:
        import scipy
    except ImportError:
        scipy = None

    versions = [APP_VERSION, CORE_VERSION, sys.version, numpy.__version__, getattr(scipy, "__version__", None)]
    if slot == BASELINE_SLOT:
        from vibrational_finder.services import preprocessing_service as service

        versions.extend((service.Baseline is not None, getattr(service.pybaselines, "__version__", None)))
    if slot == BAND_DETECTION_SLOT:
        from vibrational_finder import band_detection

        versions.extend((band_detection.find_peaks is not None, band_detection.peak_widths is not None))
    return _fingerprint(_encode(versions))


class ProcessingSession:
    """One generation of a document. The optional SDK state never enters a project snapshot."""

    def __init__(self):
        self._lock = Lock()
        self._store = None
        self._close = None

    def _discard(self):
        if self._store is not None:
            self._store.results.clear()
            self._close()
            self._store = self._close = None

    def evaluate(self, step, slot, spectrum, parameters, calculate, cancelled):
        # Account for the frozen input, baseline/correction, projected spectra and bands.
        # Rotate the Core journal together with its values, never evict a live handle alone.
        point_bytes = 24 if parameters["representation"] == "array" else (512 if slot == BAND_DETECTION_SLOT else 192)
        cost = 2048 + len(spectrum.x) * point_bytes
        if cost > _MAX_BYTES or not self._lock.acquire(blocking=False):
            return calculate()
        try:
            checkpoint()
            if self._store is not None and (len(self._store.results) >= _MAX_RESULTS
                                            or self._store.size + cost > _MAX_BYTES):
                self._discard()
            if self._store is None:
                self._store = _Workflow()
                self._close = finalize(self, self._store.app.close)
            if step.parent is not None and step.parent not in self._store.results:
                return calculate()
            result = self._store.run(step, slot, spectrum, parameters, calculate, cancelled)
            if not step.reused:
                self._store.size += cost
            if self._store.fallback:
                self._discard()
                step.output = None
            return result
        except Exception:
            self._discard()
            raise
        finally:
            self._lock.release()


class ProcessingStep:
    """Carry the accepted parent revision through one branch of a detached calculation."""

    def __init__(self, generation: object, parent=None, port: str = "spectrum"):
        self.session = generation if isinstance(generation, ProcessingSession) else None
        self.parent = parent
        self.port = port
        self.output = None
        self.reused = False

    def then(self, port: str) -> ProcessingStep:
        # External, skipped and failed methods break the trusted chain.
        return ProcessingStep(self.session if self.output is not None else None, self.output, port)

    def evaluate(self, slot: str, method: MethodRef, spectrum: SpectrumView | SignalTrace, kind, values,
                 calculate: Callable[[], _T], cancelled=None, *, representation="numerical") -> _T:
        if self.session is None:
            return calculate()
        parameters = dict(method=asdict(method), values=dict(values), kind=kind, port=self.port,
                          representation=representation)
        return self.session.evaluate(self, slot, spectrum, parameters, calculate, cancelled)

    def array(self, operation, parameters, x, y, trace, calculate):
        """Keep float64 preprocessing on the array path, including its original solver options."""
        if self.session is None or any(type(v) not in (int, float, str, bool, type(None))
                                       for v in parameters.values()):
            return calculate()
        import numpy as np

        slot = {"background": BASELINE_SLOT, "smooth": SMOOTHING_SLOT}[operation]
        method = MethodRef("raman", "raman.array." + operation, METHOD_VERSION, None)
        signal = SignalTrace(x, y, kind=trace.kind, x_unit=trace.x_unit, y_unit=trace.y_unit)

        def frozen():
            values = np.asarray(calculate(), dtype=np.float64)
            if values.shape != y.shape or not np.all(np.isfinite(values)):
                solver_fallback()
            return values.tobytes()

        data = self.evaluate(slot, method, signal, trace.kind, parameters, frozen, representation="array")
        return np.frombuffer(data, dtype=np.float64)


class _Workflow:
    """Core owns lookup, lineage and publication. Only accepted refs expose Python values."""

    def __init__(self):
        require_scientific_core()
        from scientific_core import SchemaRef
        from scientific_core.contracts import OperationContract, Port
        from scientific_core.plugins import Extension
        from scientific_core.provenance import MethodIdentity
        from scientific_core.registry import Capability
        from scientific_core.release import Release
        from scientific_core.schema import SchemaDescriptor
        from scientific_core.sdk import Application
        from scientific_core.workflow.incremental import IncrementalWorkflow

        self.results = {}
        self.inputs = {}
        self.size = 0
        self.pending = None
        self.fallback = False
        self.app = app = Application(history_host=resource_host())
        app.store.create(_PROJECT)
        self.value = SchemaRef("raman.processing.value", 1)
        self.params = SchemaRef("raman.processing.parameters", 1)
        # Input snapshots identify the exact float64 signal. Output snapshots are
        # opaque handles to detached, immutable results held only for this journal.
        app.schemas.register(SchemaDescriptor(self.value, "Signal digest or result handle", "binary"))
        app.schemas.register_validator(self.value, lambda s: len(s.payload) in (16, 32))
        app.schemas.register(SchemaDescriptor(self.params, "Native processing parameters", "json"))
        app.schemas.register_validator(self.params, lambda s: isinstance(json.loads(s.payload), dict))
        contract = OperationContract(_PROJECT, 1, (Port("input", self.value),), (Port("result", self.value),),
                                     parameters=self.params)
        app.contracts.register(contract)
        code = Path(__file__).read_bytes()
        self.release = Release("raman", METHOD_VERSION, _fingerprint(code))
        identity = MethodIdentity(_PROJECT, "raman.native", METHOD_VERSION, _fingerprint(code))
        cap = Capability(self.release.provider_id, identity, contract.ref)
        app.plugins.install(Extension(self.release, ((cap, self._calculate),)), code)
        app.permissions.grant(self.release, "execute", contract.ref)
        self.selection = app.plugins.select(cap)
        self.flow = IncrementalWorkflow(app, _PROJECT, "native", trust_history=False)

    def _input(self, digest):
        from scientific_core import ObjectId, ObjectRevision, RevisionId, RevisionRef, Snapshot
        from scientific_core.project import ProjectChange

        if digest not in self.inputs:
            ref = RevisionRef(ObjectId("s" + uuid4().hex), RevisionId("1"))
            revision = ObjectRevision(ref, Snapshot(self.value, bytes.fromhex(digest)))
            project = self.app.store.current(_PROJECT)
            self.app.commands.apply(uuid4().hex, ProjectChange(project.revision, revisions=(revision,)))
            self.app.permissions.grant(self.release, "read", ref)
            self.inputs[digest] = ref
        return self.inputs[digest]

    def _calculate(self, inputs, parameters):
        from scientific_core import ObjectId, ObjectRevision, RevisionId, RevisionRef, Snapshot
        from scientific_core.runtime.context import current_execution

        (_, source), = inputs
        expected, options, calculate = self.pending
        if source.ref != expected or parameters != options:
            raise ValueError("The processing request changed before execution.")
        token = current_runtime_checkpoint.set(current_execution().checkpoint)
        fallback_token = _fallback.set(False)
        try:
            checkpoint()
            result = calculate()
            self.fallback = _fallback.get()
            checkpoint()
        finally:
            _fallback.reset(fallback_token)
            current_runtime_checkpoint.reset(token)
        handle = uuid4()
        ref = RevisionRef(ObjectId("r" + handle.hex), RevisionId("1"))
        revision = ObjectRevision(ref, Snapshot(self.value, handle.bytes), (source.ref,))
        self.results[ref] = result
        return (("result", revision),)

    def run(self, step, slot, spectrum, parameters, calculate, cancelled):
        from scientific_core import Snapshot
        from scientific_core.provenance import Binding
        from scientific_core.workflow.incremental import Calculation
        from vibrational_finder.plugin_host.background_history import background_input_digest

        digest = background_input_digest(spectrum)
        source = step.parent or self._input(digest)
        options = Snapshot(self.params, _encode(dict(parameters, digest=digest)))
        operation = Calculation(slot, self.selection, (Binding("input", source),), options, _environment(slot))
        self.pending = source, options, calculate
        try:
            outcome = self.flow.run((operation,), cancelled=cancelled)
        finally:
            self.pending = None
        binding, = outcome.outputs[slot]
        if outcome.executed:
            self.app.permissions.grant(self.release, "read", binding.ref)
        step.output = binding.ref
        step.reused = bool(outcome.reused)
        return self.results[binding.ref]
