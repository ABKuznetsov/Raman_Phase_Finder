"""Shared selection commands and export requests for accepted phases."""

from pathlib import Path
import re

from vibrational_finder.accepted_components_controller import AcceptedComponentsController, REFERENCE_COLORS
from vibrational_finder.interface_model.panels import ACCEPTED, SELECTED_REFERENCES_LABEL
from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.plugin_api.frontend import (
    CLEAR_RESULTS, EXPORT_ACCEPTED_REFERENCES, RESULT_COLOR, SET_RESULT_VISIBLE, FrontendTable, FrontendTableRow,
)
from vibrational_finder.plugin_api.ui import ActionAvailability, ActionDescriptor
from vibrational_finder.reference_export_work import ReferenceExportRequest


ACCEPTED_REFERENCE = "accepted-reference"
ACCEPTED_ACTIONS = {
    action: ActionDescriptor(action, label, ActionAvailability(requires_project=True))
    for action, label in (
        (RESULT_COLOR, "Change color…"), (SET_RESULT_VISIBLE, "Phase visibility"),
        (CLEAR_RESULTS, "Clear accepted results"), (EXPORT_ACCEPTED_REFERENCES, "Export selected references…"),
    )
}


def accepted_reference(key: str) -> ArtifactRef:
    return ArtifactRef(ACCEPTED_REFERENCE, key)


def accepted_table(results, visible, colors, *, scored=True) -> FrontendTable:
    from .frontend_phases import match_evidence

    rows = tuple(FrontendTableRow(
        (colors.get(item.candidate.key, REFERENCE_COLORS[0]), item.candidate.name or item.candidate.entry_id,
         item.score.combined if scored else None),
        target=accepted_reference(item.candidate.key), markers=tuple(band.position for band in item.reference_bands),
        evidence=match_evidence(item) if scored else None,
        visible=item.candidate.key in visible, selection_origin=item.selection_origin,
    ) for item in results)
    return FrontendTable(ACCEPTED.id, ACCEPTED.label if scored else SELECTED_REFERENCES_LABEL,
                         tuple(column.label for column in ACCEPTED.columns), rows)


def accepted_scope(document):
    return document._generation, document.revision, document.state.active_spectrum_key


def hidden_accepted_phases(profile) -> frozenset[str]:
    if profile is None:
        return frozenset()
    return frozenset(item.candidate.key for item in profile.selected_results
                     if item.candidate.key not in profile.visible_selected_candidate_keys)


def selected_references(document, targets):
    """Resolve a nonempty selection from this spectrum or the working references."""
    if not targets or any(not isinstance(target, ArtifactRef) or target.kind != ACCEPTED_REFERENCE for target in targets):
        raise ValueError("Choose references from the current accepted list.")
    if any(not isinstance(target.id, str) or not target.id for target in targets):
        raise ValueError("Choose references from the current accepted list.")
    keys = {target.id for target in targets}
    controller = AcceptedComponentsController(document)
    results, _ = controller.selected(document.state.active_spectrum_key)
    items = tuple(item for item in results if item.candidate.key in keys)
    if len(keys) != len(targets) or len(items) != len(keys):
        raise ValueError("Choose references from the current accepted list.")
    return items


def edit_accepted_phases(document, action, targets, parameters) -> bool:
    """Keep color, visibility and history updates inside the project controller."""
    controller = AcceptedComponentsController(document)
    spectrum_id = document.state.active_spectrum_key
    if action == CLEAR_RESULTS and not targets and not parameters:
        return bool(controller.clear(spectrum_id))
    if len(targets) == 1:
        item, = selected_references(document, targets)
        key = item.candidate.key
        if action == SET_RESULT_VISIBLE and parameters.keys() == {"visible"} and type(parameters["visible"]) is bool:
            return controller.set_visible(spectrum_id, key, parameters["visible"])
        if action == RESULT_COLOR and parameters.keys() == {"color"}:
            color = parameters["color"]
            if isinstance(color, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                return controller.set_color(spectrum_id, key, color.lower())
    raise ValueError("Invalid accepted reference edit.")


def prepare_accepted_export(document, targets, paths, parameters, formats) -> ReferenceExportRequest:
    items = selected_references(document, targets)
    if len(paths) != 1 or not isinstance(paths[0], str) or not paths[0].strip() or chr(0) in paths[0]:
        raise ValueError("Choose a destination for the selected references.")
    suffix = parameters.get("suffix")
    overwrite = parameters.get("overwrite", False)
    if not isinstance(suffix, str) or type(overwrite) is not bool or parameters.keys() - {"suffix", "overwrite"}:
        raise ValueError("Choose a supported reference export format.")
    option = next((fmt for fmt in formats if fmt.info.suffix == suffix and fmt.info.can_export), None)
    if option is None:
        raise ValueError("Choose a supported reference export format.")
    path = Path(paths[0]).absolute()
    batch = len(items) > 1 or path.is_dir()
    if batch and not path.is_dir():
        raise ValueError("Choose an existing folder for the selected references.")
    if not batch and path.suffix.lower() != suffix:
        raise ValueError("The reference filename must use the selected format.")
    if overwrite and (batch or option.entry is not None):
        raise ValueError("Choose a new filename for this reference export.")
    return ReferenceExportRequest(items, path, suffix, batch=batch,
                                  codec_writer=option.write if option.entry is not None else None, overwrite=overwrite)
