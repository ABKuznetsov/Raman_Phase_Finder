"""Toolkit-independent projections and Core operations for phase analysis."""
from __future__ import annotations

from dataclasses import replace
from importlib.machinery import PathFinder

from vibrational_finder.core.spectral_metadata import excitation_wavelength_nm
from vibrational_finder.interface_model.phases import ACCEPTED, CANDIDATES
from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.plugin_api.frontend import (
    ACCEPT_PHASE, DECONVOLVE, REMOVE_PHASE, RUN_GAIN, RUN_MATCH,
    FrontendLayer, FrontendTable, FrontendTableRow,
)
from vibrational_finder.plugin_api.ui import ColorRGB, PlotCurve, PlotLabel, PlotLayerData, PlotMarker


def science_installed():
    return all(PathFinder.find_spec(name) is not None for name in ("numpy", "scipy", "pybaselines"))


def candidates(profile):
    if profile.saved_gain is not None and profile.saved_gain.ranked:
        return profile.residual_results
    return profile.results


def available(profile):
    if not science_installed():
        return ()
    actions = [RUN_MATCH]
    if profile is not None:
        accepted = {r.candidate.key for r in profile.selected_results}
        if any(r.candidate.key not in accepted for r in candidates(profile)):
            actions.append(ACCEPT_PHASE)
        if accepted:
            actions.extend((REMOVE_PHASE, RUN_GAIN, DECONVOLVE))
    return actions


def _gain(result, saved):
    if not saved or not saved.available or not saved.bands or not result.reference_bands:
        return None
    if saved.ranked:
        positions = {b.position for b in saved.bands}
        hits = sum(x in positions and 0 <= j < len(result.reference_bands)
                   for j, x in result.matched_peak_pairs or ())
    else:
        match = saved.matches.get(result.candidate.key)
        hits = len(match.pairs) if match else 0
    return f"{hits} / {len(saved.bands)}"


def tables(profile, colors):
    accepted = {r.candidate.key for r in profile.selected_results}
    for spec, items in ((CANDIDATES, candidates(profile)), (ACCEPTED, profile.selected_results)):
        rows = []
        for i, result in enumerate(items):
            card = result.candidate
            name = card.name or card.entry_id
            target = ArtifactRef(spec.id, str(i))
            if spec == ACCEPTED:
                cells = (colors.get(card.key, "#515661"), name, result.score.combined)
            else:
                gain = _gain(result, profile.saved_gain)
                cells = (card.source, card.formula, name, excitation_wavelength_nm(card),
                         None if accepted else result.score.combined, gain)
                if card.key in accepted:
                    target = None
            rows.append(FrontendTableRow(cells, target, tuple(b.position for b in result.reference_bands)))
        if rows or (spec == CANDIDATES and profile.saved_gain and profile.saved_gain.ranked):
            yield FrontendTable(spec.id, spec.label, tuple(c.label for c in spec.columns), tuple(rows))


def _rgb(value):
    try:
        return ColorRGB(*(int(value[i:i+2], 16) for i in (1, 3, 5)))
    except (ValueError, TypeError):
        return ColorRGB(81, 86, 97)


def layers(profile, colors):
    """Render saved arrays, even when the algorithm and NumPy are unavailable."""
    if not profile.selected_results or profile.spectrum is None:
        return ()
    spectrum = profile.spectrum
    units = spectrum.x_unit, spectrum.y_unit
    fit = profile.phase_fit.fit if profile.phase_fit else None
    markers, profiles = [], []
    labels = {"modes": [], "assignments": []}
    if fit is not None:
        indices = {x: i for i, x in enumerate(fit.x)}
    for result in profile.selected_results:
        key = result.candidate.key
        color = _rgb(colors.get(key, "#515661"))
        if key in profile.visible_selected_candidate_keys:
            markers.extend(PlotMarker(b.position, color=color) for b in result.reference_bands)
        if fit is not None:
            values = list(fit.background)
            for band in fit.bands:
                if band.phase_key == key:
                    peak = band.baseline + max(band.curve_y, default=0.)
                    if band.mode:
                        labels["modes"].append(PlotLabel(band.position, peak, band.mode, color))
                    if band.assignment:
                        labels["assignments"].append(PlotLabel(band.position, band.baseline, band.assignment, color))
                    for x, y in zip(band.curve_x, band.curve_y):
                        if x in indices:
                            values[indices[x]] += y
            profiles.append(PlotCurve(tuple(zip(fit.x, values)), result.candidate.name, color))
    output = [FrontendLayer("raman.phase.lines", PlotLayerData(*units, markers=tuple(markers)))]
    if fit is not None:
        output.append(FrontendLayer("raman.phase.profiles", PlotLayerData(*units, curves=tuple(profiles))))
        for name, entries in labels.items():
            if entries:
                output.append(FrontendLayer("raman.phase." + name, PlotLayerData(*units, labels=tuple(entries))))
        for key, values, color in (("background", fit.background, "#778392"), ("residual", fit.corrected, "#008573")):
            curve = PlotCurve(tuple(zip(fit.x, values)), key, _rgb(color))
            output.append(FrontendLayer("raman.phase." + key, PlotLayerData(*units, (curve,))))
    return tuple(output)


def _score(profile):
    from vibrational_finder.core.gain_types import RamanPeakPriority
    from vibrational_finder.gain_work import GainEvidenceCache, GainTableController, GainTableRequest, snapshot_gain
    from vibrational_finder.profile_state import SavedGain

    work = snapshot_gain(profile)
    if work is None:
        return None
    accepted = {r.candidate.key for r in profile.selected_results}
    refs = tuple((r.candidate.key, tuple(b.position for b in r.reference_bands))
                 for r in profile.results if r.candidate.key not in accepted and r.reference_bands)
    outcome = GainTableController(GainEvidenceCache(), lambda _: False).run(GainTableRequest(work, refs))
    evidence = outcome.evidence
    return SavedGain(evidence.bands, evidence.window, RamanPeakPriority.OFF, outcome.matches,
                     available=evidence.available)


def _selection(document, spectrum, profile, action, index):
    from vibrational_finder.accepted_components_controller import AcceptedComponentsController

    controller = AcceptedComponentsController(document)
    adding = action == ACCEPT_PHASE
    result = (candidates(profile) if adding else profile.selected_results)[index]
    key = result.candidate.key
    saved = profile.saved_gain
    if adding and saved and saved.bands and not saved.ranked and key in saved.matches:
        from vibrational_finder.raman_gain import align_gain_result, raman_priority_weights

        weights = raman_priority_weights(saved.bands, saved.window, saved.priority)
        result = align_gain_result(result, list(saved.bands), saved.matches[key], weights)
    selected = [r for r in profile.selected_results if r.candidate.key != key]
    if adding:
        selected.append(result)
    # Calculate on a detached proposed selection. Cancellation cannot leave half a change.
    saved = _score(replace(profile, selected_results=selected, saved_gain=None))

    def apply():
        changed = (controller.add(spectrum.id, result) if adding else controller.remove(spectrum.id, key))
        if changed:
            profile.saved_gain = saved
        return changed

    message = ""
    if saved is not None:
        message = f"Gain · {len(saved.bands)} bands left" if saved.available else "Gain unavailable"
    return apply, message


def _fit(document, spectrum, profile):
    from vibrational_finder.phase_subtraction_work import PhaseFitController, PhaseFitRequest, phase_fit_key

    selected = profile.selected_results
    key = phase_fit_key(spectrum, profile.processing.revision, selected)
    request = PhaseFitRequest.snapshot(key, spectrum, selected)
    result = PhaseFitController(lambda _: False).run(request).result
    if result.fit is None:
        raise ValueError("No reference bands could be fitted for the accepted phases.")

    def apply():
        profile.phase_fit = result
        document.mark_changed()
        return True

    return apply, f"{len(result.fit.bands)} bands"


def prepare(document, spectrum, command, catalog, index=None):
    """Run on the host's Core worker; return a short, guarded publication step."""
    action = command.action_id
    profile = document.state.profile_states.get(spectrum.id)
    if action in (ACCEPT_PHASE, REMOVE_PHASE):
        return _selection(document, spectrum, profile, action, index)
    if action == DECONVOLVE:
        return _fit(document, spectrum, profile)

    from vibrational_finder.analysis_controller import AnalysisController
    from vibrational_finder.core.data_sources import SourceQuery
    from vibrational_finder.gain_work import snapshot_gain
    from vibrational_finder.residual_search import ResidualSearchController, build_residual_request
    from vibrational_finder.services.candidate_search_service import CandidateSearchOptions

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
                                     candidate_gate=lambda card: query.allows_formula(card.formula))
    analysis = AnalysisController(document)
    if action == RUN_GAIN:
        work = snapshot_gain(profile)
        if work is None:
            raise ValueError("No stable Raman bands available.")
        request = build_residual_request(analysis, spectrum.id, sources, query, options, gain_input=work)
        controller = ResidualSearchController(analysis)
    else:
        request = analysis.make_request(spectrum.id, sources, query, options, use_sample_bands=False)
        controller = analysis
    outcome = controller.run(request)
    matches = outcome.result.matches
    saved = None
    if action == RUN_MATCH and profile and profile.selected_results:
        saved = _score(replace(profile, results=matches))

    def apply():
        if not controller.apply_if_current(outcome):
            return False
        if saved is not None:
            profile.saved_gain = saved
        return True

    message = f"{len(matches)} candidates"
    if outcome.result.source_failures:
        message += f" · {len(outcome.result.source_failures)} sources unavailable"
    return apply, message
