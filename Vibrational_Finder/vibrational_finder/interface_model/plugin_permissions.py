"""Permission labels for both plugin centers and program settings."""
from .language import tr
from vibrational_finder.plugin_api.analysis import DECONVOLUTION_SLOT, GAIN_SLOT, MATCH_SLOT, QUANTIFICATION_SLOT
from vibrational_finder.plugin_api.background import BASELINE_SLOT
from vibrational_finder.plugin_api.custom_analysis import CUSTOM_SLOT
from vibrational_finder.plugin_api.processing import BAND_DETECTION_SLOT, SMOOTHING_SLOT, TRANSFORM_SLOT
from vibrational_finder.plugin_api.ui import UI_ACTION_SLOT, UI_MENU_SLOT, UI_PANEL_SLOT, UI_PLOT_LAYER_SLOT, UI_WORKSPACE_SLOT
from vibrational_finder.plugin_api.project_storage import PROJECT_PUBLISH, PROJECT_READ, PROJECT_WRITE
from vibrational_finder.plugins.permissions import (
    ARTIFACT_REFERENCES_READ, DATA_REFERENCE_SET_READ, DATA_SPECTRUM_BLOCK_READ, PLACEMENT_PERMISSIONS,
    RUNTIME_INVOKE, SCIENCE_PERMISSIONS,
    SELECTED_BANDS_READ, PHASE_FIT_READ,
    SELECTED_SPECTRUM_READ, UI_ACTION_INVOKE, UI_PLOT_LAYER_ADD, UI_WORKSPACE_ADD,
)


METHOD_KINDS = {BASELINE_SLOT: "Background method", SMOOTHING_SLOT: "Smoothing method",
                 BAND_DETECTION_SLOT: "Band detection method", MATCH_SLOT: "Match scorer",
                 CUSTOM_SLOT: "Scientific analysis"}
ANALYSIS_KIND_LABELS = {
    TRANSFORM_SLOT: "Spectrum transform provider",
    GAIN_SLOT: "Gain provider",
    DECONVOLUTION_SLOT: "Deconvolution provider",
    QUANTIFICATION_SLOT: "Quantification provider",
}
_ANALYSIS_LABELS = {
    TRANSFORM_SLOT: "Share the workflow's input spectrum with this transform",
    GAIN_SLOT: "Share remaining evidence and eligible reference cards with this Gain preview",
    DECONVOLUTION_SLOT: "Share the selected spectrum and fit inputs with this deconvolution preview",
    QUANTIFICATION_SLOT: "Share the selected spectrum and phase inputs with this quantification preview",
}
_PLACEMENT_LABELS = {
    "toolbar.search": "Add a shortcut in the top toolbar",
    "menu.plugins": "Add a shortcut in the Plugins menu",
    "sidebar.processing": "Add a shortcut in the Processing panel",
}
PRESENTATION_KIND_LABELS = {
    UI_ACTION_SLOT: "Command",
    UI_MENU_SLOT: "Command placement",
    UI_PANEL_SLOT: "Panel",
    UI_PLOT_LAYER_SLOT: "Plot layer",
    UI_WORKSPACE_SLOT: "Workspace",
}
_PRESENTATION_LABELS = {
    PLACEMENT_PERMISSIONS["menu.plugins"]: _PLACEMENT_LABELS["menu.plugins"],
    PLACEMENT_PERMISSIONS["toolbar.search"]: _PLACEMENT_LABELS["toolbar.search"],
    PLACEMENT_PERMISSIONS["sidebar.processing"]: "Allow this panel in Raman's interface",
    UI_ACTION_INVOKE: "Allow this command to run",
    SELECTED_SPECTRUM_READ: "Share the selected spectrum with this command",
    PHASE_FIT_READ: "Read fitted band positions and phase assignments of the selected spectrum",
    SELECTED_BANDS_READ: "Share bands from the selected spectrum with this command",
    ARTIFACT_REFERENCES_READ: "Share available artifact references with this command",
    DATA_SPECTRUM_BLOCK_READ: "Allow this command to read spectrum data blocks from available artifacts",
    PROJECT_PUBLISH: "Add standard scientific results, spectra and maps to the project",
    PROJECT_READ: "Read this plugin’s data in the project",
    PROJECT_WRITE: "Add, replace or delete this plugin’s data in the project",
    DATA_REFERENCE_SET_READ: "Allow this command to read saved reference cards and their lines",
    RUNTIME_INVOKE: "Allow this command to run approved methods on available artifacts",
    UI_PLOT_LAYER_ADD: "Allow this plot layer to be displayed",
    UI_WORKSPACE_ADD: "Allow this workspace to be opened",
}



def permission_rows(manifest):
    scoped_methods = tuple(method for method in manifest.numerical_methods if method.placements is not None)
    rows = []
    for method in scoped_methods:
        options = [(SCIENCE_PERMISSIONS[method.slot], "Allow calculation on the selected spectrum")]
        options.extend((PLACEMENT_PERMISSIONS[target], _PLACEMENT_LABELS[target]) for target in method.placements or ())
        rows.append((method.id, f"{method.label} — {tr(METHOD_KINDS[method.slot])}", options))
    for item in manifest.presentation_contributions:
        title = f"{item.label} — {tr(PRESENTATION_KIND_LABELS[item.slot])}"
        if item.label != item.id:
            title += f" ({item.id})"
        rows.append((item.id, title, [(scope, _PRESENTATION_LABELS[scope]) for scope in item.access]))
    for item in manifest.analysis_contributions:
        title = f"{item.label} — {tr(ANALYSIS_KIND_LABELS[item.slot])}"
        if item.label != item.id:
            title += f" ({item.id})"
        rows.append((item.id, title, [(scope, _ANALYSIS_LABELS[item.slot]) for scope in item.access]))
    return rows


def permission_labels(manifest):
    return {(ident, scope): f"{ident} · {tr(label)}"
            for ident, _, choices in permission_rows(manifest) for scope, label in choices}
