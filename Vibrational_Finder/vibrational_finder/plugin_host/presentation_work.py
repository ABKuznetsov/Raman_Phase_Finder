"""Detached inputs and staged scientific calls for declarative plugin actions."""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass, field
from functools import partial

from vibrational_finder.plugin_api.project_storage import PROJECT_SCOPES
from vibrational_finder.cancellation import JobCancelled
from vibrational_finder.models import ObservedSpectrum
from vibrational_finder.plugin_api.background import SpectrumView, normalize_parameters
from vibrational_finder.plugin_api.common import BandView
from vibrational_finder.plugin_api.runtime import RUNTIME_INVOKE, InvocationContinuation, InvocationResult
from vibrational_finder.plugin_api.ui import ActionRequest, ActionResult, UIContext
from vibrational_finder.plugin_host.analysis_dispatch import AnalysisDispatcher
from vibrational_finder.plugin_host.project_storage import StorageSession
from vibrational_finder.plugin_host.data_access import DataAccessSession
from vibrational_finder.plugin_host.presentation_dispatch import PresentationAuthorization, PresentationDispatcher
from vibrational_finder.plugin_host.runtime_invoke import InvocationSession, PendingInvocation
from vibrational_finder.plugins.permissions import PHASE_FIT_READ, ARTIFACT_REFERENCES_READ, SELECTED_BANDS_READ, SELECTED_SPECTRUM_READ


MAX_TRACE_POINTS = 500_000
MAX_BANDS = 2_000
MAX_PLUGIN_LAYERS = 16


def selected_band_views(bands):
    if len(bands) > MAX_BANDS:
        raise ValueError(f"This action accepts at most {MAX_BANDS:,} selected bands.")
    return tuple(BandView(
        b.position, b.intensity, b.width or None, b.mode or None, b.assignment or None,
        prominence=b.prominence or None, confidence=b.confidence,
    ) for b in bands)


def capture_action_context(document, spectrum, authorization):
    trace = bands = None
    if spectrum is not None:
        if authorization.allows(SELECTED_SPECTRUM_READ):
            if len(spectrum.x) > MAX_TRACE_POINTS:
                raise ValueError(f"This action accepts at most {MAX_TRACE_POINTS:,} spectral points.")
            trace = SpectrumView(tuple(spectrum.x), tuple(spectrum.y), spectrum.x_unit, spectrum.y_unit)
        else:
            # Only units are used to validate the layer; the handler receives no spectrum without a grant.
            trace = SpectrumView((0.,), (0.,), spectrum.x_unit, spectrum.y_unit)
        if authorization.allows(SELECTED_BANDS_READ):
            saved = document.state.sample_bands.get(spectrum.id)
            if saved is not None:
                bands = selected_band_views(saved)
    artifacts = ()
    if document is not None and authorization.allows(ARTIFACT_REFERENCES_READ):
        artifacts = tuple(artifact.ref for artifact in document.state.artifacts)
    phase_bands = ()
    if document is not None and spectrum is not None and authorization.allows(PHASE_FIT_READ):
        from vibrational_finder.plugin_api.ui import PhaseBandView
        profile = document.state.profile_states.get(spectrum.id)
        fit = profile.phase_fit.fit if profile and profile.phase_fit else None
        if fit is not None:
            names = {r.candidate.key:r.candidate.name or r.candidate.entry_id for r in profile.selected_results}
            phase_bands = tuple(PhaseBandView(float(b.position),b.phase_key or "",
                                              names.get(b.phase_key,""),bool(b.ambiguous)) for b in fit.bands)
    identified = spectrum is not None and authorization.allows(SELECTED_SPECTRUM_READ)
    return UIContext(document is not None, trace, bands, artifacts,
                     spectrum.id if identified else "", spectrum.name if identified else "", phase_bands)


def prepare_action(dispatcher, route, document, spectrum, values, releases):
    authorization = dispatcher.authorize(
        route.method, target=route.target, panel_id=route.panel_id, workspace_id=route.workspace_id,
    )
    context = capture_action_context(document, spectrum, authorization)
    binding = authorization.entry.contribution.implementation
    dispatcher.require_context(authorization, binding.descriptor.availability, context)
    parameters = normalize_parameters(binding.descriptor.parameters, values)
    generation = document._generation if document is not None else None
    revision = document.revision if document is not None else 0
    focus = document.state.active_spectrum_key if document is not None else None
    may_invoke = authorization.allows(ARTIFACT_REFERENCES_READ) and authorization.allows(RUNTIME_INVOKE)
    read_scopes = authorization.data_read_scopes()
    snapshot = document.state.artifacts if document is not None and (may_invoke or read_scopes) else ()
    guard = partial(dispatcher.require_current, authorization)

    def require_current_data():
        guard()
        if document is not None and (
            document._generation is not generation or document.revision != revision
            or document.state.active_spectrum_key != focus
        ):
            raise JobCancelled()

    data_access = DataAccessSession(snapshot, require_current_data, read_scopes=read_scopes) if read_scopes else None
    runtime = None
    if may_invoke:
        from vibrational_finder.plugin_host.scientific_executor import ScientificStepExecutor

        runtime = InvocationSession(
            ScientificStepExecutor(releases(), AnalysisDispatcher(registry=dispatcher.registry, store=dispatcher.store)),
            snapshot, require_current_data,
        )
    storage = None
    if document is not None and any(authorization.allows(s) for s in PROJECT_SCOPES):
        storage = StorageSession(authorization, document.state.plugin_data, require_current_data, selected=context)
    return PresentationRun(authorization, ActionRequest(context, parameters), generation, revision, spectrum,
                           runtime=runtime, data_access=data_access, storage=storage)


@dataclass(frozen=True, slots=True)
class PresentationRun:
    authorization: PresentationAuthorization
    request: ActionRequest
    generation: object = field(repr=False)
    revision: int
    spectrum: ObservedSpectrum | None = field(repr=False, compare=False)
    runtime: InvocationSession | None = field(default=None, repr=False, compare=False)
    data_access: DataAccessSession | None = field(default=None, repr=False, compare=False)
    storage: StorageSession | None = field(default=None, repr=False, compare=False)

    def commit_storage(self, document):
        if self.storage is not None:
            self.storage.commit(document)


@dataclass(frozen=True, slots=True)
class PluginLayerOrigin:
    authorization: PresentationAuthorization
    generation: object = field(repr=False)
    spectrum: ObservedSpectrum | None = field(repr=False, compare=False)
    bands: tuple[BandView, ...] | None = field(repr=False)

    @classmethod
    def from_run(cls, run):
        return cls(run.authorization, run.generation, run.spectrum, run.request.context.bands)


@dataclass(frozen=True, slots=True)
class PresentationStage:
    run: PresentationRun
    invocation: PendingInvocation | None = None
    resume: ResumeAction | None = None


@dataclass(frozen=True, slots=True)
class ResumeAction:
    result: InvocationResult
    callback: InvocationContinuation | None


@dataclass(frozen=True, slots=True)
class PresentationOutcome:
    run: PresentationRun
    result: ActionResult
    next_call: PendingInvocation | None = None


@dataclass(frozen=True, slots=True)
class InvocationOutcome:
    run: PresentationRun
    resume: ResumeAction


class PresentationWork:
    def __init__(self, dispatcher: PresentationDispatcher, apply=None) -> None:
        self.dispatcher = dispatcher
        self.apply_if_current = apply

    def run(self, stage: PresentationStage) -> PresentationOutcome | InvocationOutcome:
        run = stage.run
        session = run.runtime
        # This stage is already on the task lane. No callback waits for a new
        # worker or invokes the Qt owner from this thread.
        if stage.invocation is not None:
            if session is None:
                raise ValueError("The scientific invocation has no authorized action session.")
            completed = session.execute(stage.invocation)
            return InvocationOutcome(run, ResumeAction(completed, stage.invocation.continuation))

        # A calculation provider sees its executor inputs only; these scoped
        # services belong to the action and continuation callbacks, not to it.
        with ExitStack() as stack:
            collector = stack.enter_context(session.collect()) if session is not None else None
            data = stack.enter_context(run.data_access.open()) if run.data_access is not None else None
            result = self.dispatcher.invoke_authorized(
                run.authorization, run.request, runtime=collector.runtime if collector is not None else None,
                data=data, storage=stack.enter_context(run.storage.open()) if run.storage else None,
                continuation=stage.resume.result if stage.resume is not None else None,
                on_result=stage.resume.callback if stage.resume is not None else None,
            )
        pending = collector.pending if collector is not None else None
        if pending is not None and (result.intents or result.notices):
            raise ValueError("An action must return an empty ActionResult while it has a pending scientific call.")
        return PresentationOutcome(run, result, pending)



    def complete(self, run):
        """Execute each invocation and resume the action on the current host task lane."""
        stage = PresentationStage(run)
        while True:
            outcome = self.run(stage)
            if isinstance(outcome, InvocationOutcome):
                stage = PresentationStage(run, resume=outcome.resume)
            elif outcome.next_call is not None:
                run.runtime.mark_queued(outcome.next_call)
                stage = PresentationStage(run, invocation=outcome.next_call)
            else:
                return outcome.result

    def validate(self, run, result):
        self.dispatcher.validate_result(run.authorization, result, run.request.context)
        if run.runtime is not None:
            run.runtime.require_current()
