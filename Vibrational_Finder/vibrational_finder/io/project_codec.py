from __future__ import annotations

from collections.abc import Sequence
from copy import deepcopy
from dataclasses import asdict, fields
from math import copysign, isfinite
from typing import Protocol, TypeVar, cast

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.core.gain_types import GainMatch, GainWindow, RamanPeakPriority
from vibrational_finder.core.models import CandidateRecord, MatchScore, SignalKind, SignalTrace
from vibrational_finder.core.phase_fit import (
    GAUSSIAN_ID, GAUSSIAN_VERSION, FittedBand, PhaseFitResult, PhaseSubtractionFit,
)
from vibrational_finder.core.release_identity import ReleaseIdentity
from vibrational_finder.io.scientific_artifact_codec import (
    ScientificAssetReader, ScientificAssetWriter, decode_scientific_artifacts, encode_scientific_artifacts,
)
from vibrational_finder.models import (
    CompoundCandidate,
    ObservedSpectrum,
    PluginMatchRank,
    ReferenceBandSet,
    ReferenceSpectrum,
    SpectralBand,
    VibrationalMatchResult,
)
from vibrational_finder.plugin_api.background import BackgroundResult, BaselineEstimate, MethodRef, Scalar, SpectrumView
from vibrational_finder.plugin_api.processing import SmoothingResult
from vibrational_finder.plugin_host.background_history import MaterializedBackground
from vibrational_finder.plugin_host.smoothing_history import MaterializedSmoothing
from vibrational_finder.profile_state import SavedGain, SpectrumProfileState
from vibrational_finder.processing_state import (
    MATERIALIZED_BACKGROUND_OPERATION,
    MATERIALIZED_SMOOTHING_OPERATION,
    MAX_PLUGIN_CHECKPOINTS,
    ProcessingOperation,
    SpectrumProcessingState,
    mutable_processing_value,
)
from vibrational_finder.project_model import normalize_project_state
from vibrational_finder.project_state import ProjectUiState, VibrationalProjectState
from vibrational_finder.project_series import ProjectSeries


class ProjectAssetWriter(ScientificAssetWriter, Protocol):
    def store_trace(self, folder: str, key: str, trace: SignalTrace) -> str: ...


class ProjectAssetReader(ScientificAssetReader, Protocol):
    def load_trace(
        self, member: str, cls: type[SignalTrace], *, materialized_role: str | None = None,
        materialized_kind: str = "background",
    ) -> SignalTrace: ...


_TraceT = TypeVar("_TraceT", bound=SignalTrace)
_MATERIALIZED_KINDS = {MATERIALIZED_BACKGROUND_OPERATION, MATERIALIZED_SMOOTHING_OPERATION}
_MATERIALIZED_ROLES = ("input", "baseline", "corrected")


def _object(value: object, path: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError(f"{path} must be an object.")
    return cast(dict[str, object], value)


def _array(value: object, path: str) -> list[object]:
    if not isinstance(value, list):
        raise ValueError(f"{path} must be an array.")
    return value


def _kind(value: object, path: str) -> SignalKind:
    try:
        kind = SignalKind(str(value))
    except ValueError as exc:
        raise ValueError(f"{path} contains an invalid signal kind: {value!r}.") from exc
    if kind == SignalKind.FTIR:
        raise ValueError(f"{path} contains infrared data, which RPFF does not support.")
    return kind


def _encode_band(band: SpectralBand) -> dict[str, object]:
    return {
        "position": float(band.position),
        "intensity": float(band.intensity),
        "width": float(band.width),
        "assigned_candidate_keys": list(band.assigned_candidate_keys),
        "prominence": float(band.prominence),
        "mode": band.mode,
        "assignment": band.assignment,
        "symmetry": band.symmetry,
        "polarization": band.polarization,
        "orientation": band.orientation,
        "source_comment": band.source_comment,
        "confidence": float(band.confidence),
    }


def _decode_band(value: object, path: str) -> SpectralBand:
    data = _object(value, path)
    assigned = data.get("assigned_candidate_keys", [])
    if not isinstance(assigned, list):
        raise ValueError(f"{path}.assigned_candidate_keys must be an array.")
    try:
        return SpectralBand(
            position=float(data.get("position", 0.0)),
            intensity=float(data.get("intensity", 0.0)),
            width=float(data.get("width", 0.0)),
            assigned_candidate_keys=[str(item) for item in assigned],
            prominence=float(data.get("prominence", 0.0)),
            mode=str(data.get("mode", "")),
            assignment=str(data.get("assignment", "")),
            symmetry=str(data.get("symmetry", "")),
            polarization=str(data.get("polarization", "")),
            orientation=str(data.get("orientation", "")),
            source_comment=str(data.get("source_comment", "")),
            confidence=float(data.get("confidence", 1.0)),
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{path} contains invalid band values.") from exc


def _encode_band_set(band_set: ReferenceBandSet | None) -> dict[str, object] | None:
    if band_set is None:
        return None
    return {
        "bands": [_encode_band(band) for band in band_set.bands],
        "origin": band_set.origin,
        "extraction_method": band_set.extraction_method,
        "processing_recipe": deepcopy(band_set.processing_recipe),
    }


def _decode_band_set(value: object, path: str) -> ReferenceBandSet | None:
    if value is None:
        return None
    data = _object(value, path)
    bands = _array(data.get("bands", []), f"{path}.bands")
    recipe = data.get("processing_recipe", {})
    if not isinstance(recipe, dict):
        raise ValueError(f"{path}.processing_recipe must be an object.")
    return ReferenceBandSet(
        bands=[_decode_band(item, f"{path}.bands[{index}]") for index, item in enumerate(bands)],
        origin=str(data.get("origin", "experimental")),
        extraction_method=str(data.get("extraction_method", "scipy")),
        processing_recipe=cast(dict[str, str | float | int | bool], deepcopy(recipe)),
    )


def _encode_record(record: CandidateRecord) -> dict[str, object]:
    _kind(record.kind.value, "reference.kind")
    return {
        "key": record.key,
        "source": record.source,
        "entry_id": record.entry_id,
        "name": record.name,
        "formula": record.formula,
        "kind": record.kind.value,
        "metadata": dict(record.metadata),
    }


def _decode_record(value: object, path: str) -> CandidateRecord:
    data = _object(value, path)
    metadata = data.get("metadata", {})
    if not isinstance(metadata, dict):
        raise ValueError(f"{path}.metadata must be an object.")
    return CandidateRecord(
        key=str(data.get("key", "")),
        source=str(data.get("source", "")),
        entry_id=str(data.get("entry_id", "")),
        name=str(data.get("name", "")),
        formula=str(data.get("formula", "")),
        kind=_kind(data.get("kind", SignalKind.UNKNOWN.value), f"{path}.kind"),
        metadata={str(key): str(item) for key, item in metadata.items()},
    )


def _encode_reference(
    reference: ReferenceSpectrum | None,
    assets: ProjectAssetWriter,
    key: str,
) -> dict[str, object] | None:
    if reference is None:
        return None
    return {
        "asset": assets.store_trace("references", key, reference),
        "record": _encode_record(reference.record) if reference.record is not None else None,
        "band_set": _encode_band_set(reference.band_set),
    }


def _decode_reference(
    value: object,
    assets: ProjectAssetReader,
    path: str,
) -> ReferenceSpectrum | None:
    if value is None:
        return None
    data = _object(value, path)
    member = str(data.get("asset", ""))
    if not member:
        raise ValueError(f"{path}.asset is required.")
    trace = assets.load_trace(member, ReferenceSpectrum)
    return ReferenceSpectrum(
        x=trace.x,
        y=trace.y,
        kind=trace.kind,
        name=trace.name,
        source_path=trace.source_path,
        x_unit=trace.x_unit,
        y_unit=trace.y_unit,
        record=_decode_record(data["record"], f"{path}.record") if data.get("record") is not None else None,
        band_set=_decode_band_set(data.get("band_set"), f"{path}.band_set"),
    )


def _encode_candidate(
    candidate: CompoundCandidate,
    assets: ProjectAssetWriter,
) -> dict[str, object]:
    data = _encode_record(candidate)
    data["reference"] = _encode_reference(candidate.reference, assets, candidate.key)
    data["band_set"] = _encode_band_set(candidate.band_set)
    if candidate.card_payload is not None:
        # Source adapters import project I/O during package initialization.
        from vibrational_finder.services.reference_card_io import reference_profiles

        source = candidate.card_payload
        card = deepcopy({key: value for key, value in source.items() if key not in {"profile", "profiles"}})
        profiles = []
        for index, profile in enumerate(reference_profiles(source)):
            trace = SignalTrace(profile["x"], profile["y"], kind=SignalKind.RAMAN, x_unit="", y_unit="")
            profiles.append({
                **deepcopy({key: value for key, value in profile.items() if key not in {"x", "y"}}),
                "_rpff_trace": assets.store_trace("references", f"{candidate.key}-card-{index}", trace),
            })
        if "profiles" in source:
            card["profiles"] = profiles
        elif profiles:
            card["profile"] = profiles[0]
        data["card_payload"] = card
    return data


def _decode_candidate(
    value: object,
    assets: ProjectAssetReader,
    path: str,
) -> CompoundCandidate:
    data = _object(value, path)
    record = _decode_record(data, path)
    card = None
    if data.get("card_payload") is not None:
        from vibrational_finder.services.reference_card_io import validate_reference_card

        card = deepcopy(_object(data["card_payload"], f"{path}.card_payload"))
        profiles = _array(card["profiles"], f"{path}.card_payload.profiles") if "profiles" in card else (
            [card["profile"]] if "profile" in card else []
        )
        for index, value in enumerate(profiles):
            profile = _object(value, f"{path}.card_payload profile {index}")
            trace = assets.load_trace(str(profile.pop("_rpff_trace", "")), SignalTrace)
            profile.update(x=trace.x, y=trace.y)
        validate_reference_card(card)
    return CompoundCandidate(
        key=record.key,
        source=record.source,
        entry_id=record.entry_id,
        name=record.name,
        formula=record.formula,
        kind=record.kind,
        metadata=dict(record.metadata),
        reference=_decode_reference(data.get("reference"), assets, f"{path}.reference"),
        band_set=_decode_band_set(data.get("band_set"), f"{path}.band_set"),
        card_payload=card,
    )


def _encode_score(score: MatchScore) -> dict[str, object]:
    return {field.name: getattr(score, field.name) for field in fields(MatchScore)}


def _decode_score(value: object, path: str) -> MatchScore:
    data = _object(value, path)
    try:
        return MatchScore(
            combined=float(data.get("combined", 0.0)),
            position=float(data.get("position", 0.0)),
            intensity=float(data.get("intensity", 0.0)),
            correlation=float(data.get("correlation", 0.0)),
            coverage=float(data.get("coverage", 0.0)),
            matched_features=int(data.get("matched_features", 0)),
            total_features=int(data.get("total_features", 0)),
            x_shift=float(data.get("x_shift", 0.0)),
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{path} contains invalid score values.") from exc


def _encode_result(
    result: VibrationalMatchResult,
    assets: ProjectAssetWriter,
) -> dict[str, object]:
    key = result.candidate.key
    return {
        "candidate": _encode_candidate(result.candidate, assets),
        "score": _encode_score(result.score),
        **({"selection_origin": result.selection_origin} if result.selection_origin else {}),
        "observed_bands": [_encode_band(band) for band in result.observed_bands],
        "reference_bands": [_encode_band(band) for band in result.reference_bands],
        "unassigned_bands": [_encode_band(band) for band in result.unassigned_bands],
        "aligned_reference": _encode_reference(result.aligned_reference, assets, f"{key}-aligned"),
        **({"matched_peak_pairs": result.matched_peak_pairs} if result.matched_peak_pairs is not None else {}),
        **({"score_terms": dict(result.score_terms)} if result.score_terms else {}),
        **({"match_rank": asdict(result.match_rank)} if result.match_rank is not None else {}),
    }


def _decode_result(
    value: object,
    assets: ProjectAssetReader,
    path: str,
) -> VibrationalMatchResult:
    checkpoint()
    data = _object(value, path)

    def bands(name: str) -> list[SpectralBand]:
        values = _array(data.get(name, []), f"{path}.{name}")
        return [_decode_band(item, f"{path}.{name}[{index}]") for index, item in enumerate(values)]

    if "candidate" not in data:
        raise ValueError(f"{path}.candidate is required.")
    reference_bands = bands("reference_bands")
    pairs = None
    if data.get("matched_peak_pairs") is not None:
        pairs = []
        for value in _array(data["matched_peak_pairs"], f"{path}.matched_peak_pairs"):
            entry = _array(value, f"{path}.matched_peak_pairs entry")
            if len(entry) != 2 or type(entry[0]) is not int or not 0 <= entry[0] < len(reference_bands):
                raise ValueError(f"{path}.matched_peak_pairs contains an invalid reference band index.")
            pairs.append((entry[0], float(entry[1])))
    rank = None
    if data.get("match_rank") is not None:
        raw_rank = _object(data["match_rank"], f"{path}.match_rank")
        release = _object(raw_rank.get("release"), f"{path}.match_rank.release")
        coefficients = _array(raw_rank.get("coefficients"), f"{path}.match_rank.coefficients")
        rank = PluginMatchRank(
            ReleaseIdentity(release.get("plugin_id"), release.get("version"), release.get("digest")),
            raw_rank.get("score"),
            tuple(coefficients),
        )
    terms = _object(data.get("score_terms", {}), f"{path}.score_terms")
    if len(terms) > 24 or any(len(k) > 48 or type(v) not in (int, float) or not isfinite(v)
                              for k, v in terms.items()):
        raise ValueError(f"{path} contains invalid score terms.")
    return VibrationalMatchResult(
        candidate=_decode_candidate(data["candidate"], assets, f"{path}.candidate"),
        score_terms=tuple(sorted(terms.items())),
        selection_origin=data.get("selection_origin") if data.get("selection_origin") in ("Match", "Gain", "Manual selection") else "",
        score=_decode_score(data.get("score", {}), f"{path}.score"),
        observed_bands=bands("observed_bands"),
        reference_bands=reference_bands,
        unassigned_bands=bands("unassigned_bands"),
        aligned_reference=_decode_reference(data.get("aligned_reference"), assets, f"{path}.aligned_reference"),
        matched_peak_pairs=pairs,
        match_rank=rank,
    )


def _encode_observed(
    spectrum: ObservedSpectrum,
    assets: ProjectAssetWriter,
    folder: str,
    key: str,
) -> dict[str, object]:
    return {"id": spectrum.id, "asset": assets.store_trace(folder, key, spectrum)}


def _decode_observed(value: object, assets: ProjectAssetReader, path: str) -> ObservedSpectrum:
    data = _object(value, path)
    stored_id = data.get("id")
    if not isinstance(stored_id, str) or not stored_id.strip():
        raise ValueError(f"{path}.id is required.")
    member = str(data.get("asset", ""))
    if not member:
        raise ValueError(f"{path}.asset is required.")
    spectrum = cast(ObservedSpectrum, assets.load_trace(member, ObservedSpectrum))
    spectrum.id = stored_id.strip()
    return spectrum


def _encode_processing_operation(
    operation: ProcessingOperation, assets: ProjectAssetWriter, key: str,
) -> dict[str, object]:
    encoded = {"kind": operation.kind, "parameters": mutable_processing_value(operation.parameters)}
    if operation.output is not None:
        view = operation.output
        trace = SignalTrace(x=list(view.x), y=list(view.y), kind=SignalKind.RAMAN,
                            name="processing-output", x_unit=view.x_unit, y_unit=view.y_unit)
        encoded["output_asset"] = assets.store_trace("spectra/processed", f"{key}-output", trace)
    saved = operation.materialized_background
    if saved is not None:
        result = saved.background_result
        view = result.input
        estimate = result.estimate
        materialized: dict[str, object] = {
            "version": 1,
            "method": asdict(saved.method),
            "input_digest": saved.input_digest,
            "diagnostics": {
                "backend": estimate.backend,
                "backend_version": estimate.backend_version,
                "effective_parameters": dict(estimate.effective_parameters),
                "warnings": list(estimate.warnings),
            },
        }
        x = list(view.x)
        for role, y in zip(_MATERIALIZED_ROLES, (view.y, estimate.baseline, result.corrected), strict=True):
            trace = SignalTrace(
                x=x, y=list(y), kind=SignalKind.RAMAN, name=f"materialized-background-{role}",
                x_unit=view.x_unit, y_unit=view.y_unit,
            )
            materialized[f"{role}_asset"] = assets.store_trace("spectra/processed", f"{key}-background-{role}", trace)
        encoded["materialized"] = materialized
    elif (smoothing := operation.materialized_smoothing) is not None:
        view = smoothing.input
        materialized = {
            "version": 1,
            "method": asdict(smoothing.method),
            "input_digest": smoothing.input_digest,
            "warnings": list(smoothing.result.warnings),
        }
        x = list(view.x)
        for role, y in (("input", view.y), ("output", smoothing.result.y)):
            trace = SignalTrace(
                x=x, y=list(y), kind=SignalKind.RAMAN, name=f"materialized-smoothing-{role}",
                x_unit=view.x_unit, y_unit=view.y_unit,
            )
            materialized[f"{role}_asset"] = assets.store_trace("spectra/processed", f"{key}-smoothing-{role}", trace)
        encoded["materialized"] = materialized
    return encoded


def _same_samples(left: Sequence[float], right: Sequence[float]) -> bool:
    return len(left) == len(right) and all(
        a == b and (a != 0 or copysign(1, a) == copysign(1, b)) for a, b in zip(left, right)
    )


def _validate_materialized_spectra(state: VibrationalProjectState) -> None:
    current_by_id = {spectrum.id: spectrum for spectrum in state.raman_spectra}
    for spectrum_id, profile in state.profile_states.items():
        operations = profile.processing.operations
        steps = (*operations, *profile.processing.redo)
        if not any(item.saved_samples is not None for item in steps):
            continue
        if sum(item.materialized is not None for item in steps) > MAX_PLUGIN_CHECKPOINTS:
            raise ValueError(f"Materialized history is limited to {MAX_PLUGIN_CHECKPOINTS} operations.")
        original = state.original_observed.get(spectrum_id)
        if original is None:
            raise ValueError(f"Materialized history for {spectrum_id!r} requires an embedded original spectrum.")
        try:
            SpectrumView(tuple(original.x), tuple(original.y), original.x_unit, original.y_unit)
        except ValueError as exc:
            raise ValueError(f"Materialized history for {spectrum_id!r} has an invalid original spectrum.") from exc
        current = current_by_id.get(spectrum_id)
        if current is None:
            raise ValueError(f"Materialized history for {spectrum_id!r} needs a current spectrum.")
        terminal = operations[-1].saved_samples if operations else None
        if terminal is not None:
            view, output = terminal
            for trace in (current, profile.spectrum):
                if trace is not None and (
                    (trace.x_unit, trace.y_unit) != (view.x_unit, view.y_unit)
                    or not _same_samples(trace.x, view.x)
                    or not _same_samples(trace.y, output)
                ):
                    raise ValueError(f"The current spectrum for {spectrum_id!r} does not match the saved result.")


def _materialized_profile_keys(raw_profiles: dict[str, object]) -> set[str]:
    """Reject oversized checkpoint histories before loading any trace assets."""
    keys: set[str] = set()
    for key, raw in raw_profiles.items():
        path = f"project.profile_states[{key!r}].processing"
        profile = _object(raw, f"project.profile_states[{key!r}]")
        processing = _object(profile.get("processing", {}), path)
        operations = _array(processing.get("operations", []), f"{path}.operations")
        redo = _array(processing.get("redo", []), f"{path}.redo")
        steps = (*operations, *redo)
        plugins = sum(isinstance(op, dict) and (
            "materialized" in op or str(op.get("kind", "")).strip().lower() in _MATERIALIZED_KINDS
        ) for op in steps)
        if not plugins and not any(isinstance(op, dict) and "output_asset" in op for op in steps):
            continue
        if plugins > MAX_PLUGIN_CHECKPOINTS:
            raise ValueError(f"Too many plugin checkpoints (maximum {MAX_PLUGIN_CHECKPOINTS}).")
        keys.add(key)
    return keys


def _materialized_method(value: object, path: str) -> MethodRef:
    method = _object(value, path)
    return MethodRef(
        plugin_id=cast(str, method.get("plugin_id")), contribution_id=cast(str, method.get("contribution_id")),
        version=cast(str, method.get("version")), digest=cast(str | None, method.get("digest")),
        contract_version=cast(int, method.get("contract_version")),
    )


def _decode_materialized_background(
    value: object, parameters: dict[str, object], assets: ProjectAssetReader, path: str,
) -> MaterializedBackground:
    data = _object(value, path)
    if type(data.get("version")) is not int or data["version"] != 1:
        raise ValueError(f"{path} has an unsupported materialized background version.")
    diagnostics = _object(data.get("diagnostics"), f"{path}.diagnostics")
    members = [data.get(f"{role}_asset") for role in _MATERIALIZED_ROLES]
    if not all(isinstance(item, str) and item for item in members) or len(set(members)) != len(members):
        raise ValueError(f"{path} must reference distinct input, baseline and corrected assets.")
    source, baseline, corrected = (
        assets.load_trace(cast(str, member), SignalTrace, materialized_role=role)
        for role, member in zip(_MATERIALIZED_ROLES, members, strict=True)
    )
    view = SpectrumView(tuple(source.x), tuple(source.y), source.x_unit, source.y_unit)
    for trace in (baseline, corrected):
        if (trace.x_unit, trace.y_unit) != (view.x_unit, view.y_unit) or not _same_samples(trace.x, view.x):
            raise ValueError(f"{path} trace grid and units must match the input.")
    estimate = BaselineEstimate(
        baseline=tuple(baseline.y),
        backend=cast(str, diagnostics.get("backend")),
        backend_version=cast(str | None, diagnostics.get("backend_version")),
        effective_parameters=cast(dict[str, Scalar], _object(
            diagnostics.get("effective_parameters", {}), f"{path}.diagnostics.effective_parameters",
        )),
        warnings=tuple(cast(list[str], _array(diagnostics.get("warnings", []), f"{path}.diagnostics.warnings"))),
    )
    # Validate that the three stored assets agree; never run the solver or replay the recipe here.
    result = BackgroundResult(view, estimate)
    if not _same_samples(corrected.y, result.corrected):
        raise ValueError(f"{path} corrected asset does not match the stored input and baseline.")
    return MaterializedBackground(
        method=_materialized_method(data.get("method"), f"{path}.method"),
        input_digest=cast(str, data.get("input_digest")),
        parameters=cast(dict[str, Scalar | None], parameters),
        background_result=result,
    )


def _decode_materialized_smoothing(
    value: object, parameters: dict[str, object], assets: ProjectAssetReader, path: str,
) -> MaterializedSmoothing:
    data = _object(value, path)
    if type(data.get("version")) is not int or data["version"] != 1:
        raise ValueError(f"{path} has an unsupported materialized smoothing version.")
    members = [data.get("input_asset"), data.get("output_asset")]
    if not all(isinstance(item, str) and item for item in members) or members[0] == members[1]:
        raise ValueError(f"{path} must reference distinct input and output assets.")
    source, output = (
        assets.load_trace(cast(str, member), SignalTrace, materialized_role=role, materialized_kind="smoothing")
        for role, member in zip(("input", "output"), members, strict=True)
    )
    view = SpectrumView(tuple(source.x), tuple(source.y), source.x_unit, source.y_unit)
    if (output.x_unit, output.y_unit) != (view.x_unit, view.y_unit) or not _same_samples(output.x, view.x):
        raise ValueError(f"{path} trace grid and units must match the input.")
    warnings = tuple(cast(list[str], _array(data.get("warnings", []), f"{path}.warnings")))
    return MaterializedSmoothing(
        method=_materialized_method(data.get("method"), f"{path}.method"),
        input_digest=cast(str, data.get("input_digest")),
        parameters=cast(dict[str, Scalar], parameters), input=view, result=SmoothingResult(tuple(output.y), warnings),
    )


def _encode_profile_state(
    state: SpectrumProfileState,
    assets: ProjectAssetWriter,
    profile_key: str,
) -> dict[str, object]:
    result_by_key: dict[str, VibrationalMatchResult] = {}
    for result in state.results:
        key = result.candidate.key
        if key in result_by_key:
            raise ValueError(f"profile_states[{profile_key!r}] contains duplicate result key {key!r}.")
        result_by_key[key] = result
    selected_keys: list[str] = []
    selected_entries: list[object] = []
    seen_selected: set[str] = set()
    has_snapshots = False
    for result in state.selected_results:
        key = result.candidate.key
        if key in seen_selected:
            continue
        seen_selected.add(key)
        original = result_by_key.get(key)
        if original is not None:
            selected_keys.append(key)
        if original is result:
            selected_entries.append(key)
        else:
            selected_entries.append(_encode_result(result, assets))
            has_snapshots = True
    return {
        "spectrum": (
            _encode_observed(state.spectrum, assets, "spectra/processed", f"{profile_key}-profile")
            if state.spectrum is not None
            else None
        ),
        "results": [_encode_result(result, assets) for result in state.results],
        "residual_results": [_encode_result(result, assets) for result in state.residual_results],
        **({"gain_stopped": True} if state.gain_stopped else {}),
        **({"gain": _encode_saved_gain(state.saved_gain)} if state.saved_gain is not None else {}),
        **({"phase_fit": _encode_phase_fit(state.phase_fit, assets, profile_key)} if state.phase_fit is not None else {}),
        "browse_records": [_encode_record(record) for record in state.browse_records],
        "selected_result_keys": selected_keys,
        **({"selected_results": selected_entries} if has_snapshots else {}),
        "visible_selected_candidate_keys": sorted(state.visible_selected_candidate_keys),
        "cumulative_unassigned_bands": [_encode_band(band) for band in state.cumulative_unassigned_bands],
        **({"band_detection": deepcopy(state.band_detection)} if state.band_detection else {}),
        **({"stages": {
            str(i): {"bands": [_encode_band(b) for b in bands],
                     "analysis": _encode_profile_state(profile, assets, f"{profile_key}-step-{i}")}
            for i, (bands, profile) in state.stages.items()
        }} if state.stages else {}),
        "processing": {
            "revision": state.processing.revision,
            **({"redo": [
                _encode_processing_operation(operation, assets, f"{profile_key}-redo-{index}")
                for index, operation in enumerate(state.processing.redo)
            ]} if state.processing.redo else {}),
            "operations": [
                _encode_processing_operation(operation, assets, f"{profile_key}-operation-{index}")
                for index, operation in enumerate(state.processing.operations)
            ],
        },
    }


def _decode_profile_state(
    value: object,
    assets: ProjectAssetReader,
    path: str,
) -> SpectrumProfileState:
    data = _object(value, path)
    raw_results = _array(data.get("results", []), f"{path}.results")
    results = [_decode_result(item, assets, f"{path}.results[{index}]") for index, item in enumerate(raw_results)]
    raw_residual = _array(data.get("residual_results", []), f"{path}.residual_results")
    residual_results = [
        _decode_result(item, assets, f"{path}.residual_results[{index}]")
        for index, item in enumerate(raw_residual)
    ]
    result_by_key: dict[str, VibrationalMatchResult] = {}
    for result in results:
        key = result.candidate.key
        if key in result_by_key:
            raise ValueError(f"{path}.results contains duplicate candidate key {key!r}.")
        result_by_key[key] = result
    selected_field = "selected_results" if "selected_results" in data else "selected_result_keys"
    raw_selected = _array(data.get(selected_field, []), f"{path}.{selected_field}")
    selected: list[VibrationalMatchResult] = []
    selected_keys: set[str] = set()
    for index, item in enumerate(raw_selected):
        if isinstance(item, dict) and selected_field == "selected_results":
            result = _decode_result(item, assets, f"{path}.{selected_field}[{index}]")
        else:
            key = str(item)
            if key not in result_by_key:
                raise ValueError(f"{path}.{selected_field} references missing result {key!r}.")
            result = result_by_key[key]
        if result.candidate.key in selected_keys:
            raise ValueError(f"{path}.{selected_field} contains a duplicate selected result.")
        selected_keys.add(result.candidate.key)
        selected.append(result)
    raw_browse = _array(data.get("browse_records", []), f"{path}.browse_records")
    raw_visible = _array(
        data.get("visible_selected_candidate_keys", []),
        f"{path}.visible_selected_candidate_keys",
    )
    raw_cumulative = _array(
        data.get("cumulative_unassigned_bands", []),
        f"{path}.cumulative_unassigned_bands",
    )
    spectrum_value = data.get("spectrum")
    raw_processing = data.get("processing", {})
    processing_data = _object(raw_processing, f"{path}.processing")
    raw_operations = _array(processing_data.get("operations", []), f"{path}.processing.operations")
    operations: list[ProcessingOperation] = []
    raw_redo = _array(processing_data.get("redo", []), f"{path}.processing.redo")
    for index, item in enumerate((*raw_operations, *raw_redo)):
        field = "operations" if index < len(raw_operations) else "redo"
        offset = index if field == "operations" else index - len(raw_operations)
        operation_path = f"{path}.processing.{field}[{offset}]"
        operation_data = _object(item, operation_path)
        parameters = _object(
            operation_data.get("parameters", {}),
            f"{operation_path}.parameters",
        )
        kind = str(operation_data.get("kind", "")).strip().lower()
        if not kind:
            raise ValueError(f"{operation_path}.kind is required.")
        has_checkpoint = "materialized" in operation_data
        if has_checkpoint != (kind in _MATERIALIZED_KINDS):
            raise ValueError(f"{operation_path} has inconsistent materialized processing data.")
        background = smoothing = None
        if kind == MATERIALIZED_BACKGROUND_OPERATION:
            background = _decode_materialized_background(
                operation_data["materialized"], parameters, assets, f"{operation_path}.materialized",
            )
        elif kind == MATERIALIZED_SMOOTHING_OPERATION:
            smoothing = _decode_materialized_smoothing(
                operation_data["materialized"], parameters, assets, f"{operation_path}.materialized",
            )
        output = None
        if "output_asset" in operation_data:
            member = operation_data["output_asset"]
            if has_checkpoint or not isinstance(member, str) or not member.startswith("spectra/processed/"):
                raise ValueError(f"{operation_path} has an invalid output asset.")
            trace = assets.load_trace(member, SignalTrace)
            if trace.name != "processing-output" or trace.source_path or trace.kind != SignalKind.RAMAN:
                raise ValueError(f"{operation_path} has an invalid processing output.")
            output = SpectrumView(tuple(trace.x), tuple(trace.y), trace.x_unit, trace.y_unit)
        operations.append(ProcessingOperation(kind, deepcopy(parameters), background, smoothing, output))
    try:
        processing = SpectrumProcessingState(
            operations=operations[:len(raw_operations)],
            redo=tuple(operations[len(raw_operations):]),
            revision=int(processing_data.get("revision", 0)),
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{path}.processing contains invalid values.") from exc
    stages = {}
    for key, row in _object(data.get("stages", {}), f"{path}.stages").items():
        location = f"{path}.stages[{key!r}]"
        if not isinstance(key, str) or not key.isdecimal() or len(key) > 10 or str(int(key)) != key:
            raise ValueError(f"{location} is not a processing step.")
        index = int(key)
        if index > len(operations) or index == len(processing.operations):
            raise ValueError(f"{location} is not an inactive step.")
        entry = _object(row, location)
        stage = _object(entry.get("analysis"), location)
        if stage.get("stages") or stage.get("spectrum") is not None or stage.get("processing", {}) not in (
            {}, {"revision": 0, "operations": []}
        ):
            raise ValueError(f"{location} cannot contain a nested processing history.")
        bands = [_decode_band(item, f"{location}.bands[{i}]")
                 for i, item in enumerate(_array(entry.get("bands", []), location))]
        stages[index] = (bands, _decode_profile_state(stage, assets, location))
    return SpectrumProfileState(
        stages=stages,
        band_detection=deepcopy(_object(data.get("band_detection", {}), f"{path}.band_detection")),
        spectrum=_decode_observed(spectrum_value, assets, f"{path}.spectrum") if spectrum_value is not None else None,
        results=results,
        residual_results=residual_results,
        browse_records=[_decode_record(item, f"{path}.browse_records[{index}]") for index, item in enumerate(raw_browse)],
        selected_results=selected,
        visible_selected_candidate_keys={str(item) for item in raw_visible},
        cumulative_unassigned_bands=[
            _decode_band(item, f"{path}.cumulative_unassigned_bands[{index}]")
            for index, item in enumerate(raw_cumulative)
        ],
        processing=processing,
        gain_stopped=bool(selected) and data.get("gain_stopped") is True,
        saved_gain=_decode_saved_gain(data.get("gain"), results, f"{path}.gain"),
        phase_fit=_decode_phase_fit(data.get("phase_fit"), assets, f"{path}.phase_fit"),
    )


def _encode_phase_fit(result: PhaseFitResult, assets: ProjectAssetWriter, key: str) -> dict[str, object]:
    fit = result.fit
    data: dict[str, object] = {
        "references": {name: [_encode_band(band) for band in bands] for name, bands in result.references.items()},
    }
    if fit is not None:
        x = list(fit.x)
        for name in ("measured", "corrected", "background"):
            trace = SignalTrace(x=x, y=list(getattr(fit, name)), kind=SignalKind.RAMAN)
            data[name] = assets.store_trace("spectra/processed", f"{key}-phase-{name}", trace)
        data["bands"] = [asdict(band) for band in fit.bands]
        data["peak_shape_id"] = fit.peak_shape_id
        data["peak_shape_version"] = fit.peak_shape_version
    return data


def _decode_phase_fit(value: object, assets: ProjectAssetReader, path: str) -> PhaseFitResult | None:
    if value is None:
        return None
    data = _object(value, path)
    references = {
        key: tuple(_decode_band(band, f"{path}.references[{key!r}]") for band in _array(bands, path))
        for key, bands in _object(data.get("references", {}), f"{path}.references").items()
    }
    if "corrected" not in data:
        return PhaseFitResult(references, None)
    traces = [
        assets.load_trace(str(data.get(name, "")), SignalTrace)
        for name in ("measured", "corrected", "background")
    ]
    x = traces[0].x
    if not x or any(trace.x != x or len(trace.y) != len(x) for trace in traces):
        raise ValueError(f"{path} trace coordinates do not match.")
    bands = []
    try:
        for raw_band in _array(data.get("bands", []), f"{path}.bands"):
            band_data = _object(raw_band, f"{path}.bands entry")
            curve_x, curve_y = (
                tuple(map(float, _array(band_data[name], f"{path}.bands.{name}"))) for name in ("curve_x", "curve_y")
            )
            if len(curve_x) != len(curve_y):
                raise ValueError("Mismatched curve coordinates.")
            bands.append(FittedBand(**{**band_data, "curve_x": curve_x, "curve_y": curve_y}))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{path} contains invalid fitted bands.") from exc
    measured, corrected, background = (tuple(trace.y) for trace in traces)
    return PhaseFitResult(references, PhaseSubtractionFit(
        tuple(x), measured, corrected, tuple(bands), background,
        str(data.get("peak_shape_id", GAUSSIAN_ID)), str(data.get("peak_shape_version", GAUSSIAN_VERSION)),
    ))


def _encode_saved_gain(gain: SavedGain) -> dict[str, object]:
    return {
        "bands": [_encode_band(band) for band in gain.bands],
        "window": asdict(gain.window),
        "priority": gain.priority.value,
        "matches": {key: asdict(match) for key, match in gain.matches.items()},
        "ranked": gain.ranked,
        "available": gain.available,
    }


def _decode_saved_gain(value: object, results: list[VibrationalMatchResult], path: str) -> SavedGain | None:
    if value is None:
        return None
    data = _object(value, path)
    bands = tuple(_decode_band(band, f"{path}.bands") for band in _array(data.get("bands", []), f"{path}.bands"))
    window = _object(data.get("window", {}), f"{path}.window")
    references = {result.candidate.key: len(result.reference_bands) for result in results}

    def interval(item: object) -> tuple[float, float]:
        low, high = _array(item, f"{path}.window interval")
        return float(low), float(high)

    try:
        measured = interval(window["measured"]) if window.get("measured") is not None else None
        masked = tuple(interval(item) for item in _array(window.get("masked", []), f"{path}.window.masked"))
        matches = {}
        for key, value in _object(data.get("matches", {}), f"{path}.matches").items():
            item = _object(value, f"{path}.matches[{key!r}]")
            pairs = []
            for pair in _array(item.get("pairs", []), f"{path}.matches[{key!r}].pairs"):
                i, j, delta = _array(pair, f"{path}.match pair")
                if type(i) is not int or type(j) is not int or not (0 <= i < len(bands) and 0 <= j < references.get(key, 0)):
                    raise ValueError("Gain pair contains an invalid band index.")
                pairs.append((i, j, float(delta)))
            factor = float(item.get("profile_factor", 1.))
            reduction = float(item.get("joint_reduction", 0.))
            shift = float(item.get("joint_shift", 0.))
            if not (0 < factor <= 5 and 0 <= reduction <= 1 and isfinite(shift)):
                raise ValueError("Invalid Gain profile evidence.")
            matches[key] = GainMatch(
                float(item["quality"]), float(item["shift"]), tuple(pairs),
                int(item["eligible_reference_count"]), int(item.get("strong_target", 0)), factor, reduction, shift,
            )
        return SavedGain(
            bands, GainWindow(measured, masked), RamanPeakPriority(data.get("priority", "off")), matches,
            ranked=bool(data.get("ranked", False)), available=bool(data.get("available", True)),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{path} contains invalid saved Gain results.") from exc


def _encode_ui_state(state: ProjectUiState) -> dict[str, object]:
    return {
        "display_mode": state.display_mode,
        "normalization_mode": state.normalization_mode,
        "laser_nm": float(state.laser_nm),
        "multi_offset": int(state.multi_offset),
        "reference_origin": state.reference_origin,
        "reference_view": state.reference_view,
        "enabled_sources": dict(state.enabled_sources),
        "composition_mode": state.composition_mode,
        "composition_elements": list(state.composition_elements),
        "selected_element_order": list(state.selected_element_order),
        "element_states": dict(state.element_states),
        "exclude_all_other_elements": bool(state.exclude_all_other_elements),
        "plot_view_settings": deepcopy(state.plot_view_settings),
        "tree_expansion_state": dict(state.tree_expansion_state),
        "search_mode": state.search_mode,
        "phase_search_options": dict(state.phase_search_options),
    }


def _decode_ui_state(value: object, path: str) -> ProjectUiState:
    data = _object(value, path)
    enabled_sources = data.get("enabled_sources", {})
    plot_settings = data.get("plot_view_settings", {})
    composition_elements = data.get("composition_elements", [])
    selected_element_order = data.get("selected_element_order", [])
    element_states = data.get("element_states", {})
    tree_expansion_state = data.get("tree_expansion_state", {})
    search_options = data.get("phase_search_options", {})
    if not isinstance(enabled_sources, dict):
        raise ValueError(f"{path}.enabled_sources must be an object.")
    if not isinstance(plot_settings, dict):
        raise ValueError(f"{path}.plot_view_settings must be an object.")
    if not isinstance(composition_elements, list):
        raise ValueError(f"{path}.composition_elements must be an array.")
    if not isinstance(selected_element_order, list):
        raise ValueError(f"{path}.selected_element_order must be an array.")
    if not isinstance(element_states, dict):
        raise ValueError(f"{path}.element_states must be an object.")
    if not isinstance(tree_expansion_state, dict):
        raise ValueError(f"{path}.tree_expansion_state must be an object.")
    if not isinstance(search_options, dict) or not all(isinstance(item, str) for item in search_options.values()):
        raise ValueError(f"{path}.phase_search_options must contain text settings.")
    try:
        return ProjectUiState(
            display_mode=str(data.get("display_mode", "One")),
            normalization_mode=str(data.get("normalization_mode", "none")),
            laser_nm=float(data.get("laser_nm", 532.0)),
            multi_offset=int(data.get("multi_offset", 10)),
            reference_origin=str(data.get("reference_origin", "both")),
            reference_view=str(data.get("reference_view", "profiles")),
            enabled_sources={str(key): bool(item) for key, item in enabled_sources.items()},
            composition_mode=str(data.get("composition_mode", "only")),
            composition_elements=[str(item) for item in composition_elements],
            selected_element_order=[str(item) for item in selected_element_order],
            element_states={str(key): str(item) for key, item in element_states.items()},
            exclude_all_other_elements=bool(data.get("exclude_all_other_elements", False)),
            plot_view_settings=deepcopy(plot_settings),
            tree_expansion_state={str(key): bool(item) for key, item in tree_expansion_state.items()},
            search_mode=str(data.get("search_mode", "")),
            phase_search_options=dict(search_options),
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{path} contains invalid UI settings.") from exc


def encode_project_state(
    state: VibrationalProjectState,
    assets: ProjectAssetWriter,
) -> dict[str, object]:
    _validate_materialized_spectra(state)
    artifacts = encode_scientific_artifacts(state.artifacts, assets)
    return {
        **({"tree_notes": dict(state.tree_notes)} if state.tree_notes else {}),
        "project_id": state.project_id,
        "project_name": state.project_name,
        "series": [
            {"id": item.id, "name": item.name, "spectrum_ids": list(item.spectrum_ids)}
            for item in state.series
        ],
        "spectrum_order_ids": list(state.spectrum_order_ids),
        "active_spectrum_key": state.active_spectrum_key,
        "active_profile_spectrum_key": state.active_profile_spectrum_key,
        "visible_observed_keys": sorted(state.visible_observed_keys),
        "spectra": [
            _encode_observed(spectrum, assets, "spectra/processed", f"raman-{index}")
            for index, spectrum in enumerate(state.raman_spectra)
        ],
        "original_observed": [
            {
                "source_key": source_key,
                "spectrum": _encode_observed(spectrum, assets, "spectra/observed", source_key),
            }
            for source_key, spectrum in state.original_observed.items()
        ],
        "reference_records": [_encode_record(record) for record in state.reference_records],
        "reference_spectra": [
            _encode_reference(reference, assets, f"library-{index}")
            for index, reference in enumerate(state.reference_spectra)
        ],
        "sample_metadata": deepcopy(state.sample_metadata),
        "sample_bands": {
            key: [_encode_band(band) for band in bands]
            for key, bands in state.sample_bands.items()
        },
        "profile_states": {
            key: _encode_profile_state(profile, assets, key)
            for key, profile in state.profile_states.items()
        },
        "candidate_colors": dict(state.candidate_colors),
        "working_references": [_encode_result(item, assets) for item in state.working_references],
        "visible_working_reference_keys": sorted(state.visible_working_reference_keys),
        "ui": _encode_ui_state(state.ui),
        "extensions": deepcopy(state.extensions),
        **({"artifacts": artifacts} if artifacts else {}),
    }


def decode_project_state(
    value: object,
    assets: ProjectAssetReader,
) -> VibrationalProjectState:
    data = _object(value, "project")
    artifacts = decode_scientific_artifacts(data.get("artifacts", []), assets)
    raw_spectra = _array(data.get("spectra"), "project.spectra")
    raw_originals = _array(data.get("original_observed", []), "project.original_observed")
    raw_records = _array(data.get("reference_records", []), "project.reference_records")
    raw_references = _array(data.get("reference_spectra", []), "project.reference_spectra")
    raw_visible = _array(data.get("visible_observed_keys", []), "project.visible_observed_keys")
    raw_metadata = _object(data.get("sample_metadata", {}), "project.sample_metadata")
    raw_bands = _object(data.get("sample_bands", {}), "project.sample_bands")
    raw_profiles = _object(data.get("profile_states", {}), "project.profile_states")
    materialized_keys = _materialized_profile_keys(raw_profiles)
    raw_colors = _object(data.get("candidate_colors", {}), "project.candidate_colors")
    raw_series = _array(data.get("series", []), "project.series")
    raw_order = _array(data.get("spectrum_order_ids", []), "project.spectrum_order_ids")
    extensions = data.get("extensions", {})
    if not isinstance(extensions, dict):
        raise ValueError("project.extensions must be an object.")

    originals: dict[str, ObservedSpectrum] = {}
    for index, item in enumerate(raw_originals):
        record = _object(item, f"project.original_observed[{index}]")
        source_key = str(record.get("source_key", ""))
        if not source_key:
            raise ValueError(f"project.original_observed[{index}].source_key is required.")
        if source_key in materialized_keys:
            original_record = _object(record.get("spectrum"), f"project.original_observed[{index}].spectrum")
            member = original_record.get("asset")
            if not isinstance(member, str) or not member.startswith("spectra/observed/"):
                raise ValueError(f"Materialized history for {source_key!r} requires an original observed asset.")
        originals[source_key] = _decode_observed(
            record.get("spectrum"),
            assets,
            f"project.original_observed[{index}].spectrum",
        )

    sample_metadata: dict[str, dict[str, str]] = {}
    for key, item in raw_metadata.items():
        metadata = _object(item, f"project.sample_metadata[{key!r}]")
        sample_metadata[str(key)] = {str(field): str(field_value) for field, field_value in metadata.items()}

    sample_bands: dict[str, list[SpectralBand]] = {}
    for key, item in raw_bands.items():
        values = _array(item, f"project.sample_bands[{key!r}]")
        sample_bands[str(key)] = [
            _decode_band(band, f"project.sample_bands[{key!r}][{index}]")
            for index, band in enumerate(values)
        ]

    raman_spectra = [
        _decode_observed(item, assets, f"project.spectra[{index}]")
        for index, item in enumerate(raw_spectra)
    ]
    decoded_series: list[ProjectSeries] = []
    for index, item in enumerate(raw_series):
        record = _object(item, f"project.series[{index}]")
        series_id = str(record.get("id", "")).strip()
        name = str(record.get("name", "")).strip()
        spectrum_ids = _array(record.get("spectrum_ids", []), f"project.series[{index}].spectrum_ids")
        if not series_id:
            raise ValueError(f"project.series[{index}].id is required.")
        decoded_series.append(
            ProjectSeries(id=series_id, name=name or "Series", spectrum_ids=[str(value) for value in spectrum_ids])
        )
    from vibrational_finder.interface_model.workspace_actions import valid_notes
    notes = data.get("tree_notes", {})
    if not valid_notes(notes):
        raise ValueError("Invalid project notes.")
    state = VibrationalProjectState(
        tree_notes=dict(notes),
        project_id=str(data.get("project_id", "")).strip() or VibrationalProjectState().project_id,
        project_name=str(data.get("project_name", "")).strip() or VibrationalProjectState().project_name,
        series=decoded_series,
        spectrum_order_ids=[str(item) for item in raw_order],
        active_spectrum_key=(str(data["active_spectrum_key"]) if data.get("active_spectrum_key") is not None else None),
        active_profile_spectrum_key=(
            str(data["active_profile_spectrum_key"])
            if data.get("active_profile_spectrum_key") is not None
            else None
        ),
        visible_observed_keys={str(item) for item in raw_visible},
        raman_spectra=raman_spectra,
        original_observed=originals,
        reference_records=[
            _decode_record(item, f"project.reference_records[{index}]")
            for index, item in enumerate(raw_records)
        ],
        reference_spectra=[
            reference
            for index, item in enumerate(raw_references)
            if (reference := _decode_reference(item, assets, f"project.reference_spectra[{index}]")) is not None
        ],
        sample_metadata=sample_metadata,
        sample_bands=sample_bands,
        profile_states={
            str(key): _decode_profile_state(item, assets, f"project.profile_states[{key!r}]")
            for key, item in raw_profiles.items()
        },
        candidate_colors={str(key): str(item) for key, item in raw_colors.items()},
        working_references=[
            _decode_result(item, assets, f"project.working_references[{index}]")
            for index, item in enumerate(_array(data.get("working_references", []), "project.working_references"))
        ],
        visible_working_reference_keys={
            str(item) for item in _array(data.get("visible_working_reference_keys", []),
                                         "project.visible_working_reference_keys")
        },
        ui=_decode_ui_state(data.get("ui", {}), "project.ui"),
        extensions=cast(dict[str, object], deepcopy(extensions)),
        artifacts=artifacts,
    )
    _validate_materialized_spectra(state)
    return normalize_project_state(state)
