from __future__ import annotations

from PySide6.QtCore import QObject, QSignalBlocker

from vibrational_finder import project_tree_commands as commands
from vibrational_finder.apps.frontend_workspace import apply_workspace_edit
from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.plugin_api.frontend import DELETE_PROJECT_ITEM, RENAME_PROJECT_ITEM, FrontendCommand


class ProjectTreeController(QObject):
    def __init__(self, window) -> None:
        super().__init__(window)
        self.window = window

    @property
    def project(self):
        return self.window.project

    def set_visibility(self, object_type: str, object_id: str, visible: bool) -> None:
        changed = commands.set_spectrum_visibility(self.window.document, object_type, object_id, visible)
        self.window.project_tree.set_checked_spectrum_ids(self.project.visible_observed_keys)
        if changed:
            self.window._update_selected_plot()

    def create_series(self, name: str) -> str:
        series_id = commands.create_series(self.window.document, name)
        self._changed("series", series_id)
        return series_id

    def rename_object(self, object_type: str, object_id: str, name: str) -> bool:
        doc = self.window.document
        request = FrontendCommand(RENAME_PROJECT_ITEM, doc.revision, parameters={"name": name},
                                  targets=(ArtifactRef(object_type, object_id),))
        changed = apply_workspace_edit(doc, request)
        if changed:
            self._changed(object_type, object_id)
        return changed

    def move_spectrum_to_series(self, spectrum_id: str, series_id: str | None) -> bool:
        changed = commands.move_spectrum_to_series(self.window.document, spectrum_id, series_id)
        if changed:
            self._changed("spectrum", spectrum_id)
        return changed

    def reorder_object(self, object_type: str, object_id: str, direction: int) -> bool:
        changed = commands.reorder_object(self.window.document, object_type, object_id, direction)
        if changed:
            self._changed(object_type, object_id)
        return changed

    def delete_object(self, object_type: str, object_id: str) -> bool:
        doc = self.window.document
        active = self.project.active_spectrum_key
        request = FrontendCommand(DELETE_PROJECT_ITEM, doc.revision, targets=(ArtifactRef(object_type, object_id),))
        changed = apply_workspace_edit(doc, request)
        if changed:
            self._changed(active_changed=active != self.project.active_spectrum_key, removed_kind=object_type)
        return changed

    def _changed(
        self, object_type: str | None = None, object_id: str | None = None, *,
        active_changed: bool = False, removed_kind: str | None = None,
    ) -> None:
        if active_changed:
            self.window._cancel_previous_spectrum_selection()
        if removed_kind == "spectrum":
            self.window._cancel_analysis_jobs()
            self.window._invalidate_reference_browse()
        self.window._refresh_project_tree()
        self.window.set_active_spectrum(self.project.active_spectrum_key)
        if object_type is None and self.project.active_spectrum_key is None:
            object_type, object_id = "project", self.project.project_id
        if object_type and object_id:
            with QSignalBlocker(self.window.project_tree):
                self.window.project_tree.select_object(object_type, object_id)
