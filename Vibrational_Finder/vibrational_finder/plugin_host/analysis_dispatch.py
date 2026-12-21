"""Execute a selected typed analysis provider without giving it project handles."""

from __future__ import annotations

from dataclasses import dataclass, replace
from itertools import pairwise
from math import isfinite

from vibrational_finder.cancellation import JobCancelled, checkpoint
from vibrational_finder.core.app_paths import app_data_root
from vibrational_finder.plugin_api.analysis import (
    DECONVOLUTION_SLOT, GAIN_SLOT, QUANTIFICATION_SLOT,
    DeconvolutionRequest, DeconvolutionResult, GainRequest, GainResult,
    QuantificationRequest, QuantificationResult,
)
from vibrational_finder.plugin_api.artifacts import ArtifactDiagnostics, SpectrumResult, validate_artifact_parameters
from vibrational_finder.plugin_api.background import MethodRef, ParameterSpec, SpectrumView, normalize_parameters
from vibrational_finder.plugin_api.processing import TRANSFORM_SLOT, TransformRequest, TransformResult
from vibrational_finder.plugin_host.compute_context import HostComputeContext
from vibrational_finder.plugins import PluginRegistry, RegisteredContribution, get_registry
from vibrational_finder.plugins.installed_loader import (
    analysis_parameters, approved_contribution, enabled_plugin_ids, require_active_contribution,
)
from vibrational_finder.plugins.package_store import PluginStore
from vibrational_finder.plugins.permissions import ANALYSIS_PERMISSIONS, PermissionStore


_REQUEST_TYPES = {
    GAIN_SLOT: GainRequest,
    DECONVOLUTION_SLOT: DeconvolutionRequest,
    QUANTIFICATION_SLOT: QuantificationRequest,
    TRANSFORM_SLOT: TransformRequest,
}


@dataclass(frozen=True, slots=True)
class AnalysisMethod:
    slot: str
    method: MethodRef
    label: str
    parameters: tuple[ParameterSpec, ...] = ()


def _requires_scope(slot: str, for_desktop: bool) -> bool:
    # Workflow transforms always share a spectrum, even outside the desktop.
    return for_desktop or slot == TRANSFORM_SLOT


def _binding(entry: RegisteredContribution, *, for_desktop: bool = False) -> AnalysisMethod:
    item = entry.contribution
    return AnalysisMethod(
        item.slot, MethodRef(entry.plugin_id, item.id, entry.plugin_version,
                             entry.release.digest if entry.release is not None else None), item.label,
        analysis_parameters(item) if _requires_scope(item.slot, for_desktop) else (),
    )


def _number(value: object, *, nonnegative: bool = False) -> None:
    if type(value) not in (int, float) or not isfinite(value) or (nonnegative and value < 0):
        raise ValueError("An analysis provider returned an invalid number.")


def _text(value: object) -> None:
    if not isinstance(value, str) or not value.strip() or len(value) > 1024:
        raise ValueError("An analysis result requires a named metric, unit or basis.")


def _keys(values):
    keys = set(values)
    if len(keys) != len(values):
        raise ValueError("An analysis request or result repeated a reference or evidence ID.")
    return keys


def _grid(view: SpectrumView, observed: SpectrumView) -> None:
    if (not isinstance(view, SpectrumView) or view.x != observed.x
            or (view.x_unit, view.y_unit) != (observed.x_unit, observed.y_unit)):
        raise ValueError("A fitted curve must use the measurement's grid and units.")


def _phase_keys(request):
    return _keys(tuple(phase.reference.key for phase in request.phases))


def _check_fit(request: DeconvolutionRequest, result: DeconvolutionResult) -> None:
    allowed = _phase_keys(request)
    removed = set(request.subtract)
    if not removed <= allowed:
        raise ValueError("Only supplied phases can be subtracted.")
    _grid(result.residual, request.observed)
    for curve in (result.modeled, result.background):
        if curve is not None:
            _grid(curve, request.observed)
    if not _keys(tuple(item.reference for item in result.components)) <= allowed:
        raise ValueError("The fit returned a component for an unknown phase.")
    for item in result.components:
        _grid(item.curve, request.observed)
        if item.coefficient is not None:
            _number(item.coefficient)
            _text(item.coefficient_unit)
    lower, upper = min(request.observed.x), max(request.observed.x)
    sample_indices = {x: i for i, x in enumerate(request.observed.x)}
    for fitted in result.bands:
        _number(fitted.band.position)
        if (not lower <= fitted.band.position <= upper
                or (fitted.reference is not None and fitted.reference not in allowed)
                or (fitted.subtracted and fitted.reference not in removed)):
            raise ValueError("The fit returned a band outside the allowed phases or measurement range.")
        if fitted.curve is not None:
            curve = fitted.curve
            indices = [sample_indices.get(x, -1) for x in curve.x]
            if ((curve.x_unit, curve.y_unit) != (request.observed.x_unit, request.observed.y_unit)
                    or indices[0] < 0 or any(b <= a for a, b in zip(indices, indices[1:]))):
                raise ValueError("A fitted band curve must use an ordered subgrid of the measurement.")


def _check_gain(request: GainRequest, result: GainResult) -> None:
    allowed = _keys(tuple(card.key for card in request.references))
    considered = _keys(result.evaluated)
    skipped = _keys(tuple(item.reference for item in result.skipped))
    if considered & skipped or considered | skipped != allowed:
        raise ValueError("Gain must report coverage of the supplied reference cards.")
    rows = result.candidates
    if (request.limit is not None and len(rows) > request.limit) or not _keys(
        tuple(row.match.reference for row in rows),
    ) <= considered - set(request.accepted):
        raise ValueError("Gain may only rank supplied, evaluated, not-yet-accepted phases.")
    _text(result.score_scale.metric)
    _text(result.score_scale.unit)
    evidence = _keys(tuple(item.id for item in result.evidence_bands))
    for item in result.evidence_bands:
        _text(item.id)
        _number(item.band.position)
    for row in rows:
        match = row.match
        _number(match.score)
        _number(match.shift)
        indices = set(range(len(match.reference_bands)))
        masked = set(row.masked_reference_indices)
        explained = _keys(tuple(pair.evidence_id for pair in match.pairs))
        paired = _keys(tuple(pair.reference_band_index for pair in match.pairs))
        if (not masked <= indices or not paired <= indices - masked or not explained <= evidence
                or not set(row.unexplained_evidence_ids) <= evidence - explained):
            raise ValueError("Gain reported inconsistent band alignments or masked lines.")


def _check_quantification(request: QuantificationRequest, result: QuantificationResult) -> None:
    if not _keys(tuple(item.reference for item in result.estimates)) <= _phase_keys(request):
        raise ValueError("Quantification may only report results for supplied phases.")
    if result.scale.quantity not in {"score", "profile_coefficient", "fraction", "concentration"}:
        raise ValueError("Unsupported quantitative result scale.")
    _text(result.scale.unit)
    _text(result.scale.basis)
    unit = result.scale.unit.casefold()
    if ("%" in unit or "percent" in unit) and result.scale.quantity in {"score", "profile_coefficient"}:
        raise ValueError("Scores and fit coefficients cannot be reported as a physical percentage.")
    for estimate in result.estimates:
        _number(estimate.value, nonnegative=result.scale.quantity in {"fraction", "concentration"})
        if estimate.standard_uncertainty is not None:
            _number(estimate.standard_uncertainty, nonnegative=True)


def _validate_transform_spectrum(view: SpectrumView) -> None:
    if type(view) is not SpectrumView or type(view.x) is not tuple or type(view.y) is not tuple:
        raise ValueError("A transform needs a detached SpectrumView.")
    SpectrumResult(view)  # Apply the same size and unit text limits as a saved spectrum.
    if (not view.x or len(view.x) != len(view.y)
            or any(type(value) is not float or not isfinite(value) for axis in (view.x, view.y) for value in axis)):
        raise ValueError("A transform needs paired, finite spectrum points.")
    if not (all(a < b for a, b in pairwise(view.x)) or all(a > b for a, b in pairwise(view.x))):
        raise ValueError("A transform spectrum grid must be strictly ascending or strictly descending.")


def validate_transform_input(request: TransformRequest) -> None:
    """Check the detached spectrum before it is sent to a transform."""
    if type(request) is not TransformRequest:
        raise ValueError("A transform requires a TransformRequest.")
    _validate_transform_spectrum(request.spectrum)


def validate_transform_result(_request: TransformRequest, result: TransformResult) -> None:
    """Require a saveable spectrum and provenance without constraining the new axis to the input."""
    if type(result) is not TransformResult:
        raise ValueError("A transform provider must return a TransformResult.")
    _validate_transform_spectrum(result.spectrum)
    validate_artifact_parameters(result.effective_parameters)
    if type(result.warnings) is not tuple:
        raise ValueError("Transform warnings must be a tuple of messages.")
    ArtifactDiagnostics(warnings=result.warnings)


_RESULT_TYPES = {
    GAIN_SLOT: (GainResult, _check_gain),
    DECONVOLUTION_SLOT: (DeconvolutionResult, _check_fit),
    QUANTIFICATION_SLOT: (QuantificationResult, _check_quantification),
    TRANSFORM_SLOT: (TransformResult, validate_transform_result),
}


def _preview_sequence(values, limit: int, label: str) -> None:
    if not isinstance(values, tuple) or len(values) > limit:
        raise ValueError(f"{label} must be a tuple with at most {limit:,} entries.")


def _validate_desktop_result(request, result) -> None:
    """Keep immutable results and finite, manageable plots on the owner thread."""
    _preview_sequence(result.diagnostics, 32, "Plugin diagnostics")
    for note in result.diagnostics:
        if not isinstance(note, str) or len(note) > 1024:
            raise ValueError("A plugin diagnostic must be text of up to 1,024 characters.")
    if isinstance(result, GainResult):
        _preview_sequence(result.evidence_bands, 1000, "Gain evidence")
        for rows, label in ((result.candidates, "Gain candidates"), (result.evaluated, "Evaluated references"),
                            (result.skipped, "Skipped references")):
            _preview_sequence(rows, len(request.references), label)
        for row in result.candidates:
            _preview_sequence(row.match.reference_bands, 1000, "Reference bands")
            _preview_sequence(row.match.pairs, 1000, "Band alignments")
            _preview_sequence(row.match.metrics, 32, "Candidate metrics")
            _preview_sequence(row.masked_reference_indices, 1000, "Masked reference bands")
            _preview_sequence(row.unexplained_evidence_ids, 1000, "Unexplained experimental bands")
    elif isinstance(result, DeconvolutionResult):
        _preview_sequence(result.bands, 1000, "Fitted bands")
        _preview_sequence(result.components, len(request.phases), "Fitted components")
        for band in result.bands:
            _preview_sequence(band.fit_metrics, 32, "Band fit metrics")
        curves = (request.observed, result.residual, result.modeled, result.background,
                  *(component.curve for component in result.components), *(band.curve for band in result.bands))
        total = 0
        for curve in curves:
            if curve is None:
                continue
            if not isinstance(curve, SpectrumView):
                raise ValueError("Every returned curve must use the SpectrumView contract.")
            total += len(curve.x)
            if total > 524_288:
                raise ValueError("The fit returned too many plotted points for one preview (limit 524,288).")
    else:
        _preview_sequence(result.estimates, len(request.phases), "Phase estimates")


def _validate_request(request: GainRequest | DeconvolutionRequest | QuantificationRequest | TransformRequest) -> None:
    if isinstance(request, TransformRequest):
        validate_transform_input(request)
        return
    if isinstance(request, GainRequest):
        _keys(tuple(card.key for card in request.references))
        _keys(request.accepted)
        _keys(tuple(item.id for item in request.evidence.bands))
        if request.limit is not None and (type(request.limit) is not int or request.limit < 1):
            raise ValueError("Gain requires a positive result limit.")
        residual = request.evidence.residual
        if residual is not None and (residual.x_unit, residual.y_unit) != (
            request.evidence.x_unit, request.evidence.y_unit,
        ):
            raise ValueError("The Gain residual must use the evidence units.")
        return
    phase_keys = _phase_keys(request)
    if isinstance(request, DeconvolutionRequest):
        if not _keys(request.subtract) <= phase_keys:
            raise ValueError("Only supplied phases can be subtracted.")
        return
    if request.deconvolution is not None:
        # A previous fit may have subtracted any of these accepted phases.
        _check_fit(DeconvolutionRequest(request.observed, request.phases, {}, tuple(phase_keys)),
                   request.deconvolution)


class AnalysisDispatcher:
    """Core runtime for selected scientific providers; it never applies their results."""

    def __init__(self, *, registry: PluginRegistry | None = None, store: PluginStore | None = None) -> None:
        self.registry = get_registry() if registry is None else registry
        self.store = PluginStore(app_data_root() / "plugins") if store is None else store
        self.permissions = PermissionStore(self.store.root)

    def _scope_granted(self, entry: RegisteredContribution) -> bool:
        item = entry.contribution
        scope = ANALYSIS_PERMISSIONS[item.slot]
        declared = (entry.requested_access == (scope,)
                    if item.slot == TRANSFORM_SLOT else scope in entry.requested_access)
        return (entry.release is not None and declared
                and self.permissions.allowed_for(entry.release, item.id, scope))

    def available(self, slot: str, *, for_desktop: bool = False) -> tuple[AnalysisMethod, ...]:
        if slot not in _REQUEST_TYPES:
            raise ValueError("Unsupported scientific analysis slot.")
        enabled = enabled_plugin_ids(self.store)
        methods = []
        for entry in self.registry.contributions(slot):
            if (not callable(entry.contribution.implementation) or not approved_contribution(entry, self.store, enabled)
                    or (_requires_scope(slot, for_desktop) and not self._scope_granted(entry))):
                continue
            try:
                methods.append(_binding(entry, for_desktop=for_desktop))
            except ValueError:
                continue
        return tuple(methods)

    def require_current(self, method: AnalysisMethod, *, for_desktop: bool = False) -> RegisteredContribution:
        """Resolve only this exact, still-authorized selection."""
        if method.slot not in _REQUEST_TYPES:
            raise ValueError("Unsupported scientific analysis slot.")
        try:
            entry = self.registry.resolve(method.slot, method.method.contribution_id)
        except KeyError as exc:
            raise ValueError("The selected analysis method is not installed.") from exc
        current = _binding(entry, for_desktop=for_desktop)
        if (current.method != method.method or current.label != method.label
                or (_requires_scope(method.slot, for_desktop) and current.parameters != method.parameters)
                or not callable(entry.contribution.implementation)):
            raise ValueError("The exact selected analysis release is not available.")
        self._require_active(entry, for_desktop=for_desktop)
        return entry

    def resolve_method(self, slot: str, reference: MethodRef, *, for_desktop: bool = False) -> AnalysisMethod:
        """Resolve a persisted method reference without searching other plugins."""
        if slot not in _REQUEST_TYPES:
            raise ValueError("Unsupported scientific analysis slot.")
        try:
            entry = self.registry.resolve(slot, reference.contribution_id)
        except KeyError as exc:
            raise ValueError("The selected analysis method is not installed.") from exc
        method = _binding(entry, for_desktop=for_desktop)
        if method.method != reference or not callable(entry.contribution.implementation):
            raise ValueError("The exact selected analysis release is not available.")
        self._require_active(entry, for_desktop=for_desktop)
        return method

    def _require_active(self, entry: RegisteredContribution, *, for_desktop: bool) -> None:
        require_active_contribution(entry, self.registry, self.store)
        if _requires_scope(entry.contribution.slot, for_desktop) and not self._scope_granted(entry):
            raise ValueError("This analysis method is not approved to use selected project data.")

    def run(
        self, method: AnalysisMethod,
        request: GainRequest | DeconvolutionRequest | QuantificationRequest | TransformRequest,
        *, context: HostComputeContext | None = None, for_desktop: bool = False,
    ) -> GainResult | DeconvolutionResult | QuantificationResult | TransformResult:
        if method.slot not in _REQUEST_TYPES or not isinstance(request, _REQUEST_TYPES[method.slot]):
            raise ValueError("The request does not match the selected analysis slot.")
        checkpoint()
        _validate_request(request)
        entry = self.require_current(method, for_desktop=for_desktop)
        if _requires_scope(method.slot, for_desktop):
            request = replace(request, parameters=normalize_parameters(method.parameters, request.parameters))
        try:
            context = HostComputeContext() if context is None else context
            if context.is_cancelled():
                raise JobCancelled()
            result = entry.contribution.implementation(request, context)
        except JobCancelled:
            raise
        except (Exception, SystemExit) as exc:
            raise ValueError(f"{method.label} could not calculate this analysis.") from exc
        checkpoint()
        if context.is_cancelled():
            raise JobCancelled()
        output_type, validate = _RESULT_TYPES[method.slot]
        if not isinstance(result, output_type):
            raise ValueError("The provider returned the wrong analysis result type.")
        if for_desktop and method.slot != TRANSFORM_SLOT:
            _validate_desktop_result(request, result)
        validate(request, result)
        if self.require_current(method, for_desktop=for_desktop) is not entry:
            raise ValueError("The exact selected analysis release is not available.")
        return result
