from __future__ import annotations

from PySide6.QtCore import QObject, QSignalBlocker

from vibrational_finder.interface_model.commands import Command
from vibrational_finder.interface_model.workspace_actions import VISIBILITY
from vibrational_finder.apps.frontend_workspace import apply_workspace_edit
from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.plugin_api.frontend import FrontendCommand


class ProjectTreeController(QObject):
    def __init__(self, window) -> None:
        super().__init__(window)
        self.window = window

    @property
    def project(self):
        return self.window.project

    def _edit(self, action, kind=None, key=None, **parameters):
        doc = self.window.document
        targets = (ArtifactRef(kind, key),) if kind else ()
        return apply_workspace_edit(doc, FrontendCommand(action, doc.revision, parameters, targets))

    def set_visibility(self, object_type: str, object_id: str, visible: bool) -> None:
        changed = self._edit(VISIBILITY, object_type, object_id, visible=visible)
        self.window.project_tree.set_checked_spectrum_ids(self.project.visible_observed_keys)
        if changed:
            self.window._update_selected_plot()

    def create_series(self, name: str) -> str:
        if not self._edit(Command.ADD_SERIES, name=name):
            return ""
        key = self.project.series[-1].id
        self._changed("series", key)
        return key

    def rename_object(self, object_type: str, object_id: str, name: str) -> bool:
        changed = self._edit(Command.RENAME_ITEM, object_type, object_id, name=name)
        if changed:
            self._changed(object_type, object_id)
        return changed

    def move_spectrum_to_series(self, spectrum_id: str, series_id: str | None) -> bool:
        changed = self._edit(Command.MOVE_TO_SERIES, "spectrum", spectrum_id, series=series_id or "")
        if changed:
            self._changed("spectrum", spectrum_id)
        return changed

    def reorder_object(self, object_type: str, object_id: str, direction: int) -> bool:
        if direction not in (-1, 1):
            return False
        action = Command.MOVE_UP if direction == -1 else Command.MOVE_DOWN
        changed = self._edit(action, object_type, object_id)
        if changed:
            self._changed(object_type, object_id)
        return changed

    def delete_object(self, object_type: str, object_id: str) -> bool:
        active = self.project.active_spectrum_key
        changed = self._edit(Command.DELETE_ITEM, object_type, object_id)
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
