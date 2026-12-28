"""Toolkit-independent projections and Core operations for phase analysis."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from importlib.machinery import PathFinder
from functools import cache
from typing import TYPE_CHECKING

from vibrational_finder.apps.accepted_phases import (
    ACCEPTED_REFERENCE, accepted_reference, accepted_table, hidden_accepted_phases,
)
from vibrational_finder.core.gain_types import align_gain_result, raman_priority_weights
from vibrational_finder.band_plot import band_label_view
from vibrational_finder.core.spectral_metadata import excitation_wavelength_nm
from vibrational_finder.interface_model import phase_editor
from vibrational_finder.interface_model.phase_search import ranking_release, read_options, store_options
from vibrational_finder.interface_model.phases import ACCEPTED, CANDIDATES
from vibrational_finder.plot_legends import subtraction_legend_entries
from vibrational_finder.plot_model import ordered_legend_samples, record_legend_samples
from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.plugin_api.frontend import (
    ACCEPT_PHASE, DECONVOLVE, PEAK_SHAPE, REMOVE_PHASE, RUN_GAIN, RUN_MATCH, STOP_GAIN, SET_PHASE_SEARCH_OPTIONS,
    FrontendCommand, FrontendLayer, FrontendTable, FrontendTableRow, MatchEvidence,
)
from vibrational_finder.plugin_api.ui import ColorRGB, PlotCurve, PlotLabel, PlotLayerData, PlotMarker
from vibrational_finder.plugin_api.plot_legends import LegendSample

if TYPE_CHECKING:
    from vibrational_finder.models import ObservedSpectrum, VibrationalMatchResult
    from vibrational_finder.project_document import ProjectDocument
    from vibrational_finder.services.local_reference_catalog import LocalReferenceCatalog


NO_ADDITIONAL_PHASES = "No additional phases detected (3σ threshold). Manual search is available."


def science_installed():
    return all(PathFinder.find_spec(name) is not None for name in ("numpy", "scipy", "pybaselines"))


@cache
def warm_search():
    """Called once from the desktop event loop after the window becomes visible."""
    from threading import Thread

    if not science_installed():
        return

    def prepare_libraries():
        from vibrational_finder.core.task_runtime import run_core_task
        try:
            run_core_task(load, memory_bytes=128 << 20)
            # Let Core release the grant between migration blocks.
            from vibrational_finder.services.library_index import backfill_installed
            backfill_installed()
        except Exception:
            # Optional setup must not stop Tk. Normal search reports backend errors.
            return

    def load():
        # Load numerical backends only. Never open a project, database or plugin.
        import numpy as np
        import scipy.signal
        from pybaselines import Baseline
        x = np.arange(64, dtype=float)
        Baseline(x_data=x, check_finite=False).arpls(np.sin(x) + x * .01, max_iter=2)

    Thread(target=prepare_libraries, name="raman-search-warmup", daemon=True).start()


def candidates(profile):
    if profile.saved_gain is not None and profile.saved_gain.ranked:
        return profile.residual_results
    if profile.saved_gain is not None and profile.selected_results:
        accepted = {result.candidate.key for result in profile.selected_results}
        weights = raman_priority_weights(profile.saved_gain.bands, profile.saved_gain.window, profile.saved_gain.priority)

        def score(result):
            if result.candidate.key in accepted:
                return -1.
            _, value = _gain(result, profile.saved_gain, weights)
            return 0. if value is None else value

        return sorted(profile.results, key=score, reverse=True)
    return profile.results


def available(profile):
    if not science_installed():
        return ()
    actions = [RUN_MATCH, SET_PHASE_SEARCH_OPTIONS]
    if profile is not None:
        accepted = {r.candidate.key for r in profile.selected_results}
        if profile.gain_stopped or any(r.candidate.key not in accepted for r in candidates(profile)):
            actions.append(ACCEPT_PHASE)
        if accepted:
            actions.extend((REMOVE_PHASE, RUN_GAIN, DECONVOLVE))
            if not profile.gain_stopped:
                actions.append(STOP_GAIN)
    return actions


def selection_target(profile, action, key):
    table = CANDIDATES if action == ACCEPT_PHASE else ACCEPTED
    if profile is None or (action == ACCEPT_PHASE and any(
        item.candidate.key == key for item in profile.selected_results
    )):
        return None
    results = candidates(profile) if action == ACCEPT_PHASE else profile.selected_results
    index = next((i for i, item in enumerate(results) if item.candidate.key == key), None)
    if index is None:
        return None
    return accepted_reference(key) if action == REMOVE_PHASE else ArtifactRef(table.id, str(index))


def _selection_index(profile, action, targets):
    if profile is not None and len(targets) == 1:
        target = targets[0]
        table = CANDIDATES if action == ACCEPT_PHASE else ACCEPTED
        items = candidates(profile) if action == ACCEPT_PHASE else profile.selected_results
        if isinstance(target, ArtifactRef) and action == REMOVE_PHASE and target.kind == ACCEPTED_REFERENCE:
            index = next((i for i, item in enumerate(items) if item.candidate.key == target.id), None)
            if index is not None:
                return index
        if (isinstance(target, ArtifactRef) and target.kind == table.id and isinstance(target.id, str)
                and len(target.id) <= 10 and target.id.isascii() and target.id.isdecimal()):
            index = int(target.id)
            if target.id == str(index) and index < len(items):
                key = items[index].candidate.key
                if action == REMOVE_PHASE or all(item.candidate.key != key for item in profile.selected_results):
                    return index
    raise ValueError("Choose a phase from the current table.")


def _gain(result, saved, weights):
    if not saved or not saved.available or not saved.bands or not result.reference_bands:
        return None, None
    if saved.ranked:
        positions = {b.position for b in saved.bands}
        hits = sum(x in positions and 0 <= j < len(result.reference_bands)
                   for j, x in result.matched_peak_pairs or ())
        score = result.score.combined
    else:
        match = saved.matches.get(result.candidate.key)
        hits = len(match.pairs) if match else 0
        if match is None:
            score = 0.
        else:
            score = match.score(weights)
    return f"{hits} / {len(saved.bands)} · {score:.1f}", score


def match_evidence(result, saved=None, weights=(), *, ranked=False):
    """Use the exact band pairs underlying the displayed score. Never rerun a search."""
    card, score = result.candidate, result.score
    if saved and not saved.ranked:
        match = saved.matches.get(card.key)
        if not match:
            return None
        indices = {i for i, _, _ in match.pairs}
        pairs = tuple((j, saved.bands[i].position) for i, j, _ in match.pairs)
        return MatchEvidence(
            card.entry_id, match.score(weights), match.position_score,
            100 * len(indices) / len(saved.bands), match.shift, len(indices), len(saved.bands), pairs,
            tuple(b.position for i, b in enumerate(saved.bands) if i not in indices),
            priority=saved.priority.value, masked=saved.window.masked, measured=saved.window.measured,
            terms=match.terms(weights),
        )
    rank = result.match_rank if ranked else None
    return MatchEvidence(
        card.entry_id, score.combined, score.position, score.coverage, score.x_shift,
        score.matched_features, score.total_features,
        tuple(result.matched_peak_pairs) if result.matched_peak_pairs is not None else None,
        tuple(b.position for b in result.unassigned_bands),
        f"{rank.release.plugin_id} {rank.release.version}" if rank else "",
        saved.priority.value if saved else "", saved.window.masked if saved else (),
        saved.window.measured if saved else None, tuple(sorted(result.score_terms)),
    )


def tables(profile, colors):
    accepted = {r.candidate.key for r in profile.selected_results}
    pending = candidates(profile)
    fixed = tuple(r.candidate.name or r.candidate.entry_id for r in profile.selected_results)
    model_rank = not accepted and any(result.match_rank is not None for result in pending)
    saved = profile.saved_gain
    weights = raman_priority_weights(saved.bands, saved.window, saved.priority) if saved and not saved.ranked else ()
    rows = []
    for i, result in enumerate(pending):
        card = result.candidate
        name = card.name or card.entry_id
        already_accepted = card.key in accepted
        target = None if already_accepted else ArtifactRef(CANDIDATES.id, str(i))
        gain, gain_score = (None, None) if already_accepted else _gain(result, saved, weights)
        score = (result.match_rank.score if result.match_rank else None) if model_rank else result.score.combined
        cells = (card.source, card.formula, name, excitation_wavelength_nm(card),
                 None if accepted else score, gain)
        evidence = match_evidence(result, saved if gain is not None else None, weights, ranked=model_rank)
        if fixed and gain and evidence and not already_accepted:
            evidence = replace(evidence, combination=(*fixed, name))
        rows.append(FrontendTableRow(cells, target, tuple(b.position for b in result.reference_bands),
                                     gain_score, evidence=evidence))
    if rows or saved and saved.ranked:
        columns = tuple("Model rank" if model_rank and c.label == "Match" else c.label for c in CANDIDATES.columns)
        yield FrontendTable(CANDIDATES.id, CANDIDATES.label, columns, tuple(rows))
    if accepted:
        yield accepted_table(profile.selected_results, profile.visible_selected_candidate_keys, colors)


def _rgb(value):
    try:
        return ColorRGB(*(int(value[i:i+2], 16) for i in (1, 3, 5)))
    except (ValueError, TypeError):
        return ColorRGB(81, 86, 97)


def plot_projection(spectrum, profile, colors, editor, settings, *, stored=None, observed_bands=(),
                    offset=0., normalization=(0., 1.)):
    units = spectrum.x_unit, spectrum.y_unit
    if not editor.fitted and not stored:
        if not profile or not profile.selected_results:
            return (), ()
        from vibrational_finder.apps.frontend_references_plot import reference_projection

        return reference_projection(spectrum, profile.selected_results, profile.visible_selected_candidate_keys,
                                    colors, settings, observed_bands=observed_bands,
                                    residual_bands=profile.cumulative_unassigned_bands, offset=offset)

    traces = {t.field: t.checked for t in editor.traces}
    hidden = hidden_accepted_phases(profile) if not stored else frozenset()
    output = []
    experiment = None
    if stored:
        _, bands, background, _ = stored
    else:
        fit = profile.phase_fit.fit
        bands, background = fit.bands, (fit.x, fit.background)
        spectrum = replace(spectrum, x=fit.x, y=fit.corrected)
        if traces["experiment"]:
            experiment = fit.x, fit.measured
        if traces["residual"]:
            curve = PlotCurve(tuple(zip(fit.x, fit.corrected)), "residual", _rgb("#008573"))
            output.append(FrontendLayer("raman.phase.residual", PlotLayerData(*units, (curve,))))
    phases = {row.key: (row.name, row.color) for row in editor.rows}
    if PathFinder.find_spec("numpy") is None:
        layers, samples = _offline_layers(bands, background, editor, units, hidden, offset, normalization)
    else:
        layers, samples = _subtraction_layers(
            spectrum, phases, bands, settings, background, experiment, hidden, traces.get("residual", True),
            offset, normalization,
        )
    entries = subtraction_legend_entries(
        phases, samples, background=background is not None and traces.get("background", True)
        and settings.get("layer_background_visible", True), experiment=experiment is not None,
        residual=stored is not None or traces.get("residual", True),
        residual_color="#000000" if settings.get("all_observed_black", False) else "#d81b60",
    )
    return (*output, *layers), entries


def _subtraction_layers(spectrum, phases, bands, settings, background, experiment, hidden, residual_visible,
                        offset, normalization):
    from vibrational_finder import plot_model as plot
    from vibrational_finder.plot_subtraction import build_subtraction_plot

    content = build_subtraction_plot(
        spectrum, phases, bands, settings, offset=offset, normalization=normalization, exportable=True,
        background=background, experiment=experiment, residual_visible=residual_visible, hidden_phases=hidden,
    )
    curves, markers, labels, annotations = [], [], [], []
    for item in content.items:
        if isinstance(item, plot.PlotCurve):
            points = tuple(zip(item.x, item.y))
            color = _rgb(item.pen.color)
            if item.connect == "pairs":
                # Guides are independent two-point segments, never a continuous polyline.
                curves.extend(PlotCurve(points[i:i + 2], "", color) for i in range(0, len(points), 2))
            else:
                curves.append(PlotCurve(points, item.tag.object_id or "", color))
        elif isinstance(item, plot.PlotMarkers):
            markers.extend(PlotMarker(x, y, color=_rgb(item.pen.color)) for x, y in zip(item.x, item.y))
        elif isinstance(item, plot.PlotLabel):
            labels.append(PlotLabel(item.x, item.y, item.text, _rgb(item.color)))
            annotations.append(band_label_view(item))
    layer = FrontendLayer("raman.phase.components", PlotLayerData(
        spectrum.x_unit, spectrum.y_unit, tuple(curves), tuple(markers), tuple(labels)), annotations=tuple(annotations))
    return (layer,), content.legend_samples


def _offline_layers(bands, background, editor, units, hidden, offset, normalization):
    """Saved arrays stay viewable on a Tk installation without NumPy."""
    from vibrational_finder.models import SpectralBand
    from vibrational_finder.plot_model import build_band_annotations

    axis, baseline = background or ((), ())
    indices = {x: i for i, x in enumerate(axis)}
    curves, markers, labels, annotation_views = [], [], [], []
    samples = {}
    origin, scale = normalization

    def level(y):
        return (y - origin) * scale + offset

    traces = {t.field: t.checked for t in editor.traces}
    if traces["background"] and background:
        curves.append(PlotCurve(tuple((x, level(y)) for x, y in zip(axis, baseline)), "background", _rgb("#778392")))
    for row in editor.rows:
        options = {t.field: t.checked for t in row.controls}
        if row.key in hidden or not options["visible"]:
            continue
        color = _rgb(row.color)
        values = list(baseline)
        for band in bands:
            if band.phase_key != row.key:
                continue
            points = []
            for x, y in zip(band.curve_x, band.curve_y):
                if x in indices:
                    values[indices[x]] += y
                    points.append((x, level(baseline[indices[x]] + y)))
                else:
                    points.append((x, level(band.baseline + y)))
            if options["gaussians"] and points:
                curves.append(PlotCurve(tuple(points), row.name, color))
                record_legend_samples(samples, row.key, LegendSample("dash"))
            if options["markers"] and traces["removed_markers" if band.removed else "remaining_markers"]:
                markers.append(PlotMarker(band.position, color=color))
                record_legend_samples(samples, row.key, LegendSample("tick" if band.removed else "marker"))
            mode, assignment = options["modes"], options["assignments"]
            annotations, swatches = build_band_annotations(
                SpectralBand(position=band.position, intensity=max(map(abs, band.curve_y), default=0.),
                             mode=band.mode, assignment=band.assignment),
                band.position, level(band.baseline + max(band.curve_y, default=0.)), row.color,
                row.key, f"subtraction-{band.position}", phase_name=row.name,
                mode=mode, assignment=assignment,
                position=options["positions"] or (mode or assignment) and not (mode and band.mode or assignment and band.assignment),
            )
            labels.extend(PlotLabel(item.x, item.y, item.text, color) for item in annotations)
            annotation_views.extend(map(band_label_view, annotations))
            record_legend_samples(samples, row.key, *swatches)
        if options["profile"] and background:
            curves.append(PlotCurve(tuple((x, level(y)) for x, y in zip(axis, values)), row.name, color))
            record_legend_samples(samples, row.key, LegendSample("line"))
    layer = FrontendLayer("raman.phase.components", PlotLayerData(*units, tuple(curves), tuple(markers), tuple(labels)),
                          annotations=tuple(annotation_views))
    return (layer,), ordered_legend_samples(samples)


def _score(profile, priority, cache):
    from vibrational_finder.unassigned_bands import copy_spectral_bands
    from vibrational_finder.gain_work import GainTableController, GainTableRequest, snapshot_gain
    from vibrational_finder.profile_state import SavedGain

    work = snapshot_gain(profile)
    if work is None:
        return None
    accepted = {r.candidate.key for r in profile.selected_results}
    refs = tuple((r.candidate.key, tuple(copy_spectral_bands(r.reference_bands)))
                 for r in profile.results if r.candidate.key not in accepted and r.reference_bands)
    outcome = GainTableController(cache, lambda _: False).run(GainTableRequest(work, refs))
    evidence = outcome.evidence
    if evidence.bands and outcome.matches:
        from vibrational_finder.services.mixture_fit import rank_profiles
        fixed = [row.candidate.reference for row in profile.selected_results]
        if all(ref is not None for ref in fixed):
            weights = raman_priority_weights(evidence.bands, evidence.window, priority)
            preview = [align_gain_result(row, list(evidence.bands), match, weights)
                       for row in profile.results
                       if (match := outcome.matches.get(row.candidate.key)) and match.pairs]
            rank_profiles(work.spectrum, preview, fixed, 8., evidence.window)
            for row in preview:
                terms = dict(row.score_terms)
                if "joint_reduction" in terms:
                    key = row.candidate.key
                    outcome.matches[key] = replace(outcome.matches[key], joint_reduction=terms["joint_reduction"],
                                                   joint_shift=terms["joint_shift"])
    return SavedGain(evidence.bands, evidence.window, priority, outcome.matches,
                     available=evidence.available)


def aligned_candidate(result, saved):
    key = result.candidate.key
    if saved and saved.bands and not saved.ranked and key in saved.matches:
        weights = raman_priority_weights(saved.bands, saved.window, saved.priority)
        return align_gain_result(result, list(saved.bands), saved.matches[key], weights)
    return result


def _selection(document, spectrum, profile, action, index, priority, cache, supplied):
    from vibrational_finder.accepted_components_controller import AcceptedComponentsController
    from vibrational_finder.gain_work import automatic_gain
    from vibrational_finder.profile_state import SpectrumProfileState

    controller = AcceptedComponentsController(document)
    adding = action == ACCEPT_PHASE
    profile = profile or SpectrumProfileState(spectrum=spectrum)
    result = supplied if supplied is not None else (candidates(profile) if adding else profile.selected_results)[index]
    key = result.candidate.key
    if adding and supplied is None:
        result = aligned_candidate(result, profile.saved_gain)
    if adding:
        origin = "Manual selection"
        if supplied is None and not profile.gain_stopped:
            if not profile.selected_results:
                origin = "Match"
            elif profile.saved_gain and profile.saved_gain.bands:
                _, score = _gain(result, profile.saved_gain, raman_priority_weights(
                    profile.saved_gain.bands, profile.saved_gain.window, profile.saved_gain.priority))
                if score and score > 0 and automatic_gain(result):
                    origin = "Gain"
        result = replace(result, selection_origin=origin)
    selected = [r for r in profile.selected_results if r.candidate.key != key]
    if adding:
        selected.append(result)
    # Calculate on a detached proposed selection. Cancellation cannot leave half a change.
    current = profile.results if any(item.candidate.key == key for item in profile.results) or not adding else [
        *profile.results, result,
    ]
    saved = None if profile.gain_stopped else _score(
        replace(profile, results=current, selected_results=selected, saved_gain=None), priority, cache)

    def apply():
        changed = (controller.add(spectrum.id, result) if adding else controller.remove(spectrum.id, key))
        if changed:
            controller.profile(spectrum.id).saved_gain = saved
        return changed

    message = "Manual selection" if profile.gain_stopped and selected else ""
    if saved is not None:
        if not saved.available:
            message = "Gain unavailable"
        elif not saved.bands:
            message = NO_ADDITIONAL_PHASES
        else:
            message = f"Gain · {len(saved.bands)} bands left"
    return apply, message


def _fit(document, spectrum, profile, shape=None):
    from vibrational_finder.phase_subtraction_work import PhaseFitController, PhaseFitRequest

    selected = profile.selected_results
    key = phase_editor.fit_key(document.state, spectrum.id, shape)
    request = PhaseFitRequest.snapshot(key, spectrum, selected)
    result = PhaseFitController(lambda _: False).run(request).result
    if result.fit is None:
        raise ValueError("No reference bands could be fitted for the accepted phases.")

    def apply():
        phase_editor.commit_fit(document, spectrum.id, result)
        return True

    return apply, phase_editor.fit_status(*phase_editor.fit_counts(result.fit))


@dataclass(frozen=True, slots=True)
class PhaseRequest:
    document: ProjectDocument
    spectrum: ObservedSpectrum
    command: FrontendCommand
    catalog: Callable[[], LocalReferenceCatalog]
    stamp: tuple[object, int, str]
    index: int | None = None
    supplied: VibrationalMatchResult | None = None

    @classmethod
    def capture(cls, document, spectrum, command, catalog, *, supplied=None):
        index = None
        if command.action_id in (ACCEPT_PHASE, REMOVE_PHASE) and supplied is None and command.reference_fetch is None:
            profile = document.state.profile_states.get(spectrum.id)
            index = _selection_index(profile, command.action_id, command.targets)
        return cls(document, spectrum, command, catalog, (document._generation, document.revision, spectrum.id),
                   index, supplied)

    def current(self):
        return self.stamp == (self.document._generation, self.document.revision, self.document.state.active_spectrum_key)


@dataclass(frozen=True, slots=True)
class PhaseOutcome:
    request: PhaseRequest
    apply: Callable[[], bool]
    message: str


class PhaseAnalysisController:
    """Shared worker and guarded commit for desktop and headless commands."""

    def __init__(self):
        from vibrational_finder.gain_work import GainEvidenceCache

        self.cache = GainEvidenceCache()

    def run(self, request):
        from vibrational_finder.cancellation import JobCancelled, report_task_progress
        from vibrational_finder.core.task_runtime import run_core_task

        if not request.current():
            raise JobCancelled()

        def work():
            if request.command.action_id in (RUN_MATCH, RUN_GAIN):
                report_task_progress(0, None, "Preparing spectrum and databases…")
            apply, message = prepare(request.document, request.spectrum, request.command, request.catalog,
                                     request.index, cache=self.cache, supplied=request.supplied)
            return PhaseOutcome(request, apply, message)

        return run_core_task(work)

    def apply_if_current(self, outcome):
        from vibrational_finder.cancellation import checkpoint

        checkpoint()
        return outcome.request.current() and outcome.apply()


def prepare(document, spectrum, command, catalog, index=None, *, cache=None, supplied=None):
    """Run on the host's Core worker; return a short, guarded publication step."""
    action = command.action_id
    profile = document.state.profile_states.get(spectrum.id)
    if action == RUN_MATCH and profile is not None and profile.selected_results:
        action = RUN_GAIN
    from vibrational_finder.core.gain_types import RamanPeakPriority
    from vibrational_finder.gain_work import GainEvidenceCache

    settings = read_options(document.state)
    priority = RamanPeakPriority(settings.peak_priority)
    cache = cache if cache is not None else GainEvidenceCache()
    if action == STOP_GAIN:
        if not profile or not profile.selected_results or profile.gain_stopped:
            raise ValueError("No active Gain search.")

        def stop():
            profile.gain_stopped = True
            profile.saved_gain = None
            profile.residual_results.clear()
            document.mark_changed()
            return True

        return stop, "Gain stopped. Select phases manually."
    if action == ACCEPT_PHASE and command.reference_fetch is not None:
        from vibrational_finder.reference_card_work import ReferenceCardRequest, ReferenceCardController

        source = catalog()
        fetch = command.reference_fetch
        record = source.native_record(fetch.key)
        if record is None or (fetch.expected_revision is not None and source.fetch(fetch).card is None):
            raise ValueError("Reference unavailable")
        request = ReferenceCardRequest(record, source, (spectrum.id, document.revision), spectrum=spectrum)
        supplied = ReferenceCardController(lambda _: False).run(request).accepted
        if supplied is None:
            raise ValueError("Reference unavailable")
    if action in (ACCEPT_PHASE, REMOVE_PHASE):
        return _selection(document, spectrum, profile, action, index, priority, cache, supplied)
    if action in (DECONVOLVE, PEAK_SHAPE):
        shape = (command.parameters["id"], command.parameters["version"]) if action == PEAK_SHAPE else None
        return _fit(document, spectrum, profile, shape)

    from vibrational_finder.analysis_controller import AnalysisController
    from vibrational_finder.core.data_sources import SourceQuery
    from vibrational_finder.gain_work import automatic_gain, snapshot_gain
    from vibrational_finder.residual_search import ResidualSearchController, build_residual_request
    from vibrational_finder.services.candidate_search_service import CandidateSearchOptions

    if action == RUN_GAIN:
        work = snapshot_gain(replace(profile, saved_gain=None) if profile else None)
        if work is None:
            raise ValueError("No stable Raman bands available.")
        evidence = cache.prepare(work)
        if evidence.available and not evidence.bands:
            # Keep original Match rows available for manual acceptance.
            from vibrational_finder.profile_state import SavedGain

            def publish_empty_gain():
                profile.gain_stopped = False
                profile.saved_gain = SavedGain((), evidence.window, priority)
                profile.residual_results = []
                document.mark_changed()
                return True

            return publish_empty_gain, NO_ADDITIONAL_PHASES
        work = replace(work, prepared=evidence)

    sources = catalog().band_search_sources()
    if not sources:
        raise ValueError("No enabled local reference source.")
    filters = document.state.ui.element_states
    query = command.reference_query
    query = SourceQuery(
        text=query.text.strip() if query else "", kind=spectrum.kind,
        required_elements=query.required_elements if query else frozenset(k for k, v in filters.items() if v == "required"),
        excluded_elements=query.excluded_elements if query else frozenset(k for k, v in filters.items() if v == "excluded"),
    )
    options = CandidateSearchOptions(auto_match=True, primary_raman=action == RUN_MATCH,
                                     candidate_gate=lambda card: query.allows_formula(card.formula),
                                     peak_priority=priority,
                                     match_ranker=ranking_release(settings.match_ranker) if action == RUN_MATCH else None)
    analysis = AnalysisController(document)
    if action == RUN_GAIN:
        request = build_residual_request(analysis, spectrum.id, sources, query, options, gain_input=work)
        controller = ResidualSearchController(analysis, cache)
    else:
        confirmed = settings.band_source == "confirmed"
        if confirmed and not document.state.sample_bands.get(spectrum.id):
            raise ValueError("No confirmed Raman bands. Add bands or use Apply detected in Band search, "
                             "or choose Automatic band detection in Identify compounds settings.")
        request = analysis.make_request(spectrum.id, sources, query, options, use_sample_bands=confirmed)
        request = replace(request, band_search=False)
        controller = analysis
    outcome = controller.run(request)
    matches = outcome.result.matches

    def apply():
        if not controller.apply_if_current(outcome):
            return False
        if action == RUN_GAIN:
            profile.gain_stopped = False
        if not document.state.ui.phase_search_options:
            store_options(document, asdict(settings))
        return True

    stopped = action == RUN_GAIN and not any(map(automatic_gain, matches)) and not outcome.result.source_failures
    message = NO_ADDITIONAL_PHASES if stopped else f"{len(matches)} candidates"
    if outcome.result.source_failures:
        message += f" · {len(outcome.result.source_failures)} sources unavailable"
    return apply, message
