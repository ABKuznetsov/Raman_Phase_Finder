from __future__ import annotations

from PySide6.QtCore import QObject

from vibrational_finder import project_tree_commands as commands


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
        changed = commands.rename_object(self.window.document, object_type, object_id, name)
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
        changed = commands.delete_object(self.window.document, object_type, object_id)
        if changed:
            self._changed()
        return changed

    def _changed(self, object_type: str | None = None, object_id: str | None = None) -> None:
        self.window._refresh_project_tree()
        if object_type and object_id:
            self.window.project_tree.select_object(object_type, object_id)
        self.window.set_active_spectrum(self.project.active_spectrum_key)
