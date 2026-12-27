"""Project hierarchy, focus and visibility commands shared by frontends."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from vibrational_finder.models import ObservedSpectrum
from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.plugin_api.frontend import ProjectTreeItem, SET_PROJECT_NOTE
from vibrational_finder.project_document import ProjectDocument
from vibrational_finder.project_model import observed_by_id, observed_spectra, spectrum_identity_aliases
from vibrational_finder.project_series import ProjectSeries, assign_spectrum_to_series


@dataclass(frozen=True, slots=True)
class SpectrumSelection:
    spectrum: ObservedSpectrum | None
    changed: bool


def project_tree_items(state, *, spectra=None) -> tuple[ProjectTreeItem, ...]:
    """Public names and stable targets for one project revision."""
    visible = observed_spectra(state) if spectra is None else spectra

    def node(kind, key, name):
        return ProjectTreeItem(ArtifactRef(kind, key), name, state.tree_notes.get(f"{kind}:{key}", ""))

    return (
        node("project", state.project_id, state.project_name),
        *(node("series", item.id, item.name) for item in state.series),
        *(node("spectrum", item.id, item.name) for item in visible),
    )


def set_project_note(document, target, text):
    """Keep free text separate from instrument metadata and local preferences."""
    if not isinstance(text, str) or "\0" in text:
        return False
    state = document.state
    if not any(item.target == target for item in project_tree_items(state)):
        return False
    key = f"{target.kind}:{target.id}"
    text = text if text.strip() else ""
    notes = state.tree_notes.copy()
    if notes.get(key, "") == text:
        return False
    if text:
        notes[key] = text
    else:
        notes.pop(key, None)
    document.workspace_edit(SET_PROJECT_NOTE, notes)
    return True


def select_spectrum(
    document: ProjectDocument, spectrum_id: str | None, *,
    before_change: Callable[[], None] | None = None,
) -> SpectrumSelection | None:
    """Apply raman.spectrum.select without editing project content or visibility.

    An unknown ID is a stale request; explicit None opens the reference-only view.
    The adapter can cancel work for the old selection before the new one is stored.
    """
    if spectrum_id is not None:
        target = next((trace for trace in document.state.raman_spectra if trace.id == spectrum_id), None)
        if target is None:
            return None
        if not isinstance(target.x, list) or not isinstance(target.y, list):
            from vibrational_finder.io.project_sqlite import materialize

            materialize(target)
    changed = document.state.active_spectrum_key != spectrum_id
    if changed:
        if before_change is not None:
            generation = document._generation
            before_change()
            if document._generation is not generation:
                return None
        spectrum = document.focus_spectrum(spectrum_id)
    else:
        spectrum = document.active_spectrum()
    return SpectrumSelection(spectrum, changed)


def set_spectrum_visibility(
    document: ProjectDocument, object_type: str, object_id: str, visible: bool,
) -> bool:
    """Toggle one spectrum or the current members of a series without moving focus."""
    project = document.state
    if object_type == "spectrum" and any(trace.id == object_id for trace in project.raman_spectra):
        target_ids = (object_id,)
    elif object_type == "series":
        series = next((item for item in project.series if item.id == object_id), None)
        if series is None or not series.spectrum_ids:
            return False
        target_ids = tuple(series.spectrum_ids)
    else:
        return False
    checked = project.visible_observed_keys
    return document.set_visible_spectra(checked.union(target_ids) if visible else checked.difference(target_ids))


def create_series(document: ProjectDocument, name: str) -> str:
    series = ProjectSeries.create(name)
    document.state.series.append(series)
    _changed(document)
    return series.id


def rename_object(document: ProjectDocument, object_type: str, object_id: str, name: str) -> bool:
    project = document.state
    clean_name = str(name).strip()
    if not clean_name or "\0" in clean_name:
        return False
    if object_type == "project" and object_id == project.project_id:
        target = project
        attribute = "project_name"
    elif object_type == "series":
        target = next((item for item in project.series if item.id == object_id), None)
        attribute = "name"
    elif object_type == "spectrum":
        target = observed_by_id(project).get(object_id)
        attribute = "name"
    else:
        return False
    if target is None or getattr(target, attribute) == clean_name:
        return False
    setattr(target, attribute, clean_name)
    _changed(document)
    return True


def move_spectrum_to_series(document: ProjectDocument, spectrum_id: str, series_id: str | None) -> bool:
    project = document.state
    if spectrum_id not in observed_by_id(project):
        return False
    if series_id and all(item.id != series_id for item in project.series):
        return False
    before = [list(item.spectrum_ids) for item in project.series]
    assign_spectrum_to_series(project.series, spectrum_id, series_id)
    if before == [item.spectrum_ids for item in project.series]:
        return False
    _changed(document)
    return True


def reorder_object(document: ProjectDocument, object_type: str, object_id: str, direction: int) -> bool:
    if direction not in {-1, 1}:
        return False
    project = document.state
    if object_type == "series":
        collection = project.series
        ids = [item.id for item in collection]
    elif object_type == "spectrum":
        collection = project.spectrum_order_ids
        ids = list(collection)
    else:
        return False
    if object_id not in ids:
        return False
    index = ids.index(object_id)
    target = index + direction
    if not 0 <= target < len(collection):
        return False
    collection[index], collection[target] = collection[target], collection[index]
    _changed(document)
    return True


def delete_object(document: ProjectDocument, object_type: str, object_id: str) -> bool:
    project = document.state
    if object_type == "series":
        before = len(project.series)
        project.series = [item for item in project.series if item.id != object_id]
        if len(project.series) == before:
            return False
        project.tree_notes.pop(f"series:{object_id}", None)
        project.ui.tree_expansion_state.pop(f"series:{object_id}", None)
        _changed(document)
        return True
    if object_type != "spectrum":
        return False
    spectrum = observed_by_id(project).get(object_id)
    if spectrum is None:
        return False
    project.raman_spectra = [item for item in project.raman_spectra if item.id != object_id]
    project.spectrum_order_ids = [item for item in project.spectrum_order_ids if item != object_id]
    for series in project.series:
        series.remove_spectrum(object_id)
    project.tree_notes.pop(f"spectrum:{object_id}", None)
    project.sample_metadata.pop(object_id, None)
    project.sample_bands.pop(object_id, None)
    project.profile_states.pop(object_id, None)
    project.visible_observed_keys.discard(object_id)
    remaining_paths = {item.source_path for item in project.raman_spectra if item.source_path}
    unused_aliases = set(spectrum_identity_aliases(spectrum)).difference(
        alias for item in project.raman_spectra for alias in spectrum_identity_aliases(item)
    )
    for key, original in list(project.original_observed.items()):
        if key in unused_aliases or (original.id == object_id and original.source_path not in remaining_paths):
            project.original_observed.pop(key, None)
    _changed(document)
    return True


def _changed(document: ProjectDocument) -> None:
    document.normalize_workspace()
    document.mark_changed()
