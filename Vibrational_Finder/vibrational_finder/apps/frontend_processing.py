"""Shared processing projections and revision-checked preview proposals for FrontendHost."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from vibrational_finder.band_controller import band_target
from vibrational_finder.interface_model.bands import BAND_COLUMNS
from vibrational_finder.interface_model.commands import Command
from vibrational_finder.interface_model.language import tr
from vibrational_finder.interface_model.processing import CALIBRATION_SECTION, panel_operation, preview_parameters
from vibrational_finder.plugin_api.common import freeze_parameters
from vibrational_finder.plugin_api.frontend import (
    ADD_PLOT_BAND, DELETE_PLOT_BAND, MOVE_PLOT_BAND, FrontendLayer, FrontendTable, FrontendTableRow, ProcessingPreview,
)
from vibrational_finder.plugin_api.plot_bands import BAND_PREVIEW_LAYER
from vibrational_finder.plugin_api.ui import ActionAvailability, ActionDescriptor, PlotCurve, PlotLayerData, PlotMarker

if TYPE_CHECKING:
    from vibrational_finder.models import ObservedSpectrum
    from vibrational_finder.apps.band_detection_preview import BandDetectionPreview


BAND_TABLE = "raman.bands.measured"
BAND_ACTIONS = (Command.ADD_BAND, Command.EDIT_BAND, Command.DELETE_BAND)
PLOT_BAND_ACTIONS = {
    action: ActionDescriptor(action, label, ActionAvailability(requires_project=True))
    for action, label in (
        (ADD_PLOT_BAND, "Add peak here"), (MOVE_PLOT_BAND, "Move peak"), (DELETE_PLOT_BAND, "Delete peak"),
    )
}
_REQUIRED = ActionAvailability(requires_project=True, requires_spectrum=True)
ACTIONS = {cmd: ActionDescriptor(cmd.value, label, _REQUIRED) for cmd, label in (
    (Command.PREVIEW_PROCESSING, "Preview"),
    (Command.APPLY_PROCESSING, "Apply preview"),
    (Command.CANCEL_PROCESSING, "Cancel"),
    (Command.RESET_PROCESSING, "Reset spectrum"),
    (Command.ADD_BAND, "Add manual band"),
    (Command.EDIT_BAND, "Edit band"),
    (Command.DELETE_BAND, "Delete selected"),
)}


def stamp(doc):
    return (doc._generation, doc.revision, doc.state.active_spectrum_key) if doc else None


@dataclass(frozen=True, slots=True)
class Proposal:
    state: tuple
    view: ProcessingPreview
    layers: tuple[FrontendLayer, ...]
    commit: Callable[[], object]
    spectrum: "ObservedSpectrum | None" = None
    band_detection: "BandDetectionPreview | None" = None
    reject: Callable[[], None] | None = None

    def current(self, doc):
        return self.state == stamp(doc)


def prepare_calibration(doc, values):
    """Use one axis correction path for direct commands and interactive previews."""
    from uuid import uuid4
    from vibrational_finder.interface_model.processing import processing_section
    from vibrational_finder.plugin_api.common import ArtifactRef

    return prepare(doc, processing_section(CALIBRATION_SECTION), values,
                   ArtifactRef("processing-preview", uuid4().hex))


def band_table(spectrum_id, bands):
    return FrontendTable(BAND_TABLE, "Bands", tuple(label for label, _, _ in BAND_COLUMNS),
                         tuple(FrontendTableRow(tuple(getattr(band, key) for _, key, _ in BAND_COLUMNS),
                                                band_target(spectrum_id, index))
                               for index, band in enumerate(bands)))


def edit_band(doc, command):
    from vibrational_finder.band_controller import BandController

    p = command.parameters
    if command.action_id == Command.ADD_BAND and not p:
        value = None
    elif command.action_id == Command.DELETE_BAND and p.keys() == {"row"}:
        value = p["row"]
    elif command.action_id == Command.EDIT_BAND and p.keys() == {"row", "field", "text"}:
        value = [p["row"], p["field"], p["text"]]
    else:
        raise ValueError("Invalid band edit.")
    BandController(doc).edit_row(doc.state.active_spectrum_key, command.action_id, value)


def prepare(doc, section, params, target, *, provider=None, releases=None):
    """Run on the worker. No mutation until the host accepts this exact proposal."""
    from vibrational_finder.processing_controller import SpectrumProcessingController

    reject = None
    state = stamp(doc)
    spectrum = doc.active_spectrum()
    key = spectrum.id
    controller = SpectrumProcessingController(doc)
    kind = section.operation or section.key
    if section.key == CALIBRATION_SECTION:
        params = preview_parameters(section, params)
    message = ""
    layers = []
    output = None
    detected = None

    def curve(name, label, x, y, *, replace=True):
        data = PlotLayerData(spectrum.x_unit, spectrum.y_unit, (PlotCurve(tuple(zip(x, y, strict=True)), label),))
        layers.append(FrontendLayer(name, data, replaces_trace=replace))

    if kind in ("smooth", "bands") or provider is not None:
        from vibrational_finder.plugin_api.background import BASELINE_SLOT
        from vibrational_finder.plugin_api.processing import BAND_DETECTION_SLOT, SMOOTHING_SLOT
        from vibrational_finder.apps.band_detection_preview import BandDetectionPreview, band_detection_choice
        from vibrational_finder.apps.numerical_processing_work import (
            NumericalPreviewRequest, NumericalPreviewWork, builtin_method,
        )

        slot = section.method_slot
        if slot == BAND_DETECTION_SLOT:
            method, values = band_detection_choice(spectrum.kind, params, provider)
        else:
            method, values = builtin_method(slot, params) if provider is None else (provider, params)
        request = NumericalPreviewRequest.snapshot(doc, spectrum, slot, method, values,
                                                   releases if provider is not None else None)
        view = request.spectrum
        outcome = NumericalPreviewWork.run(request)
        if request.cursor is not None:
            def reject():
                request.cursor.reject(outcome.operation)
        result = outcome.result
        if slot in (BASELINE_SLOT, SMOOTHING_SLOT):
            def commit():
                request.commit(controller, outcome.operation)

        if slot == BASELINE_SLOT:
            message = " · ".join(result.estimate.warnings)
            curve("raman.background.baseline", "Estimated background", view.x, result.estimate.baseline, replace=False)
            curve("raman.background.corrected", "Corrected spectrum", view.x, result.corrected)
        elif slot == SMOOTHING_SLOT:
            message = " · ".join(result.warnings)
            curve("raman.processing.smooth", section.title_key, view.x, result.y)
        else:
            detected = BandDetectionPreview.from_outcome(outcome)
            message = detected.message
            # Keep the X-position layer for clients that predate the band plot projection.
            markers = tuple(PlotMarker(band.position, label=f"{band.position:g}") for band in detected.result.bands)
            layers.append(FrontendLayer(BAND_PREVIEW_LAYER, PlotLayerData(view.x_unit, view.y_unit, markers=markers)))

            def commit():
                return detected.apply(doc)
    elif kind == "background" and params["method"] in ("auto", "arpls"):
        from vibrational_finder.background_commands import BackgroundCommands, run_background_preview

        commands = BackgroundCommands(doc)
        power = params["log10_lambda"] if params["method"] == "arpls" else None
        preview = run_background_preview(commands.prepare_preview(log10_lambda=power))
        def reject():
            preview.request.cursor.reject(preview.operation)

        result = preview.material.background_result
        message = " · ".join(result.estimate.warnings)
        curve("raman.background.baseline", "Estimated background", result.input.x, result.estimate.baseline, replace=False)
        curve("raman.background.corrected", "Corrected spectrum", result.input.x, result.corrected)

        def commit():
            commands.apply(preview)
    else:
        prepared = controller.prepare_transform(key, panel_operation(section, params))
        output = prepared.spectrum
        if kind == "background":
            baseline = (a - b for a, b in zip(spectrum.y, output.y, strict=True))
            curve("raman.background.baseline", "Estimated background", spectrum.x, baseline, replace=False)
        curve("raman.processing." + section.key, section.title_key, output.x, output.y)
        if section.key == CALIBRATION_SECTION:
            message = tr("Corrected axis range {low} to {high} {unit}").format(
                low=f"{min(output.x):.12g}", high=f"{max(output.x):.12g}", unit=output.x_unit,
            ).rstrip()

        def commit():
            return controller.apply_transform(prepared)

    def checked_commit():
        if stamp(doc) != state:
            raise ValueError(tr("The spectrum or project changed. Preview again."))
        if detected is None and provider is not None and releases.resolve(provider).spec.slot != section.method_slot:
            raise ValueError("This processing method is unavailable.")
        return commit()

    return Proposal(
        state, ProcessingPreview(target, section.key, freeze_parameters(params), message, provider,
                                 band_detection=detected.view if detected is not None else None),
        tuple(layers), checked_commit, output, detected, reject,
    )
