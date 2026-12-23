"""Shared projection of fitted phases, saved display preferences and versioned peak models."""

from vibrational_finder.core.phase_fit import GAUSSIAN_ID, GAUSSIAN_VERSION
from vibrational_finder.plugin_api.frontend import PeakModel, PhaseEditorView, PhaseRow, PhaseToggle

from .language import tr
from .plot_controls import PHASE_DISPLAY, trace_setting


GAUSSIAN = (GAUSSIAN_ID, GAUSSIAN_VERSION)


def preferred_shape(state, spectrum_id):
    shapes = state.ui.plot_view_settings.get("phase_peak_shapes")
    choice = shapes.get(spectrum_id) if isinstance(shapes, dict) else None
    if isinstance(choice, (list, tuple)) and len(choice) == 2 and all(isinstance(s, str) and s for s in choice):
        return tuple(choice)
    profile = state.profile_states.get(spectrum_id)
    fit = profile.phase_fit.fit if profile and profile.phase_fit else None
    return (fit.peak_shape_id, fit.peak_shape_version) if fit else GAUSSIAN


def peak_models(selected, registry=None):
    """Projecting a saved result must not load a plugin or silently substitute another model."""
    from vibrational_finder.plugins import PEAK_SHAPE

    if registry is None:
        models = [PeakModel(*GAUSSIAN, "Gaussian")]
    else:
        from vibrational_finder.plugins.installed_loader import approved_peak_shape

        models = [PeakModel(e.contribution.id, e.plugin_version, e.contribution.label)
                  for e in registry.contributions(PEAK_SHAPE) if approved_peak_shape(e)]
    if not any((m.id, m.version) == selected for m in models):
        if registry is not None:
            try:
                entry = registry.resolve(PEAK_SHAPE, selected[0], version=selected[1])
            except KeyError:
                pass
            else:
                if not approved_peak_shape(entry):
                    return (*models, PeakModel(*selected, entry.contribution.label, False))
                models.append(PeakModel(*selected, entry.contribution.label))
                return tuple(models)
        models.append(PeakModel(*selected, selected[0], False))
    return tuple(models)


def shape_label(model):
    name = tr(model.label) if model.id == GAUSSIAN_ID else model.label
    label = f"{name} · {model.version}"
    return label if model.available else f"{label} · {tr('Unavailable')}"


def store_shape(document, spectrum_id, shape):
    from vibrational_finder.plot_view_commands import apply_plot_view_command

    settings = document.state.ui.plot_view_settings
    shapes = settings.get("phase_peak_shapes")
    shapes = dict(shapes) if isinstance(shapes, dict) else {}
    shapes[spectrum_id] = list(shape)
    apply_plot_view_command(document, {"phase_peak_shapes": shapes})


def commit_fit(document, spectrum_id, result):
    profile = document.state.profile_states[spectrum_id]
    fit = result.fit
    if fit is not None:
        shape = (fit.peak_shape_id, fit.peak_shape_version)
        if preferred_shape(document.state, spectrum_id) != shape:
            store_shape(document, spectrum_id, shape)
    if profile.phase_fit is not result:
        profile.phase_fit = result
        document.mark_changed()


def fit_key(state, spectrum_id, shape=None):
    from vibrational_finder.phase_subtraction_work import phase_fit_key

    profile = state.profile_states.get(spectrum_id)
    if not profile or not profile.selected_results or profile.spectrum is None:
        return None
    identifier, version = shape or preferred_shape(state, spectrum_id)
    return phase_fit_key(profile.spectrum, profile.processing.revision, profile.selected_results,
                         peak_shape_id=identifier, peak_shape_version=version)


def phase_records(profile, colors, references=None):
    records = {}
    for result in profile.selected_results if profile else ():
        c = result.candidate
        if references is not None and c.key not in references:
            continue
        bands = references[c.key] if references is not None else result.reference_bands
        records[c.key] = (c.name or c.entry_id, colors.get(c.key, "#1a73e8"), tuple(bands))
    return records


def phase_rows(records, settings, columns=PHASE_DISPLAY.columns):
    rows = []
    for key, (name, color, bands) in records.items():
        options = settings.get(key, {})
        flags = tuple(PhaseToggle(field, label, bool(options.get(field, default)))
                      for label, field, default in columns)
        rows.append(PhaseRow(key, name, color, len(bands), flags))
    return tuple(rows)


def trace_controls(settings, traces=PHASE_DISPLAY.traces):
    return tuple(PhaseToggle(key, label, bool(settings.get(trace_setting(key), default)))
                 for label, key, default in traces)


def stored_subtraction(state, spectrum_id):
    from vibrational_finder.io.phase_subtraction_metadata import PHASE_SUBTRACTION_METADATA, subtraction_details

    profile = state.profile_states.get(spectrum_id)
    if profile and profile.selected_results:
        return None
    data = state.sample_metadata.get(spectrum_id, {}).get(PHASE_SUBTRACTION_METADATA)
    if data:
        details = subtraction_details(data)
        if details[1]:
            return details
    return None


def editor_view(state, spectrum_id, registry=None, display=PHASE_DISPLAY, *, stored=None):
    profile = state.profile_states.get(spectrum_id)
    saved = profile.phase_fit if profile else None
    shape = preferred_shape(state, spectrum_id)
    fit = saved.fit if saved else None
    if fit and (fit.peak_shape_id, fit.peak_shape_version) != shape:
        fit = None
    settings = state.ui.plot_view_settings
    records = phase_records(profile, state.candidate_colors, saved.references if fit else None)
    traces = display.traces
    counts = fit_counts(fit)
    if stored:
        phases, bands, _, shape = stored
        records = {key: (name, color, tuple(b for b in bands if b.phase_key == key))
                   for key, (name, color) in phases.items()}
        traces = tuple(t for t in traces if t[1] not in ("experiment", "residual"))
        counts = band_counts(bands)
    rows = phase_rows(records, settings.get("subtraction_phase_layers", {}), display.columns)
    return PhaseEditorView(peak_models(shape, registry), shape, trace_controls(settings, traces), rows,
                           fit is not None, *counts, saved_output=stored is not None, models_loaded=registry is not None)


def fit_counts(fit):
    return band_counts(fit.bands if fit else ())


def band_counts(bands):
    removed = sum(b.removed for b in bands)
    return removed, len(bands) - removed, sum(b.ambiguous for b in bands)


def fit_status(removed, retained, ambiguous):
    if not removed and not retained:
        return tr("No resolved bands were found in the measured spectrum.")
    return tr("Subtracted {removed} · retained {retained} · ambiguous {ambiguous}").format(
        removed=removed, retained=retained, ambiguous=ambiguous)


def display_fields_valid(parameters):
    return (parameters.keys() in ({"field", "visible"}, {"phase", "field", "visible"})
            and isinstance(parameters.get("field"), str) and type(parameters.get("visible")) is bool
            and isinstance(parameters.get("phase", ""), str))


def set_display(document, editor, parameters):
    from vibrational_finder.plot_view_commands import apply_plot_view_command, set_subtraction_phase_layers

    field, visible = parameters.get("field"), parameters.get("visible")
    if not editor or not display_fields_valid(parameters):
        return False
    if "phase" not in parameters and any(t.field == field for t in editor.traces):
        return apply_plot_view_command(document, {trace_setting(field): visible})
    if "phase" in parameters:
        row = next((r for r in editor.rows if r.key == parameters["phase"]), None)
        if row and any(t.field == field for t in row.controls):
            return set_subtraction_phase_layers(document, (row.key,), field, visible)
    return False


def save_output(document, spectrum_id, fit, records):
    from vibrational_finder.processing_controller import SpectrumProcessingController

    if fit is None or preferred_shape(document.state, spectrum_id) != (fit.peak_shape_id, fit.peak_shape_version):
        raise ValueError("Recalculate the phase subtraction first.")
    phases = {key: (name, color) for key, (name, color, _) in records.items()}
    return SpectrumProcessingController(document).save_phase_subtraction(spectrum_id, fit, phases)
