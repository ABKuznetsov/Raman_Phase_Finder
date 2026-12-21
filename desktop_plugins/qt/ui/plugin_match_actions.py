"""Opt-in desktop entry point for an independently installed Match scorer."""

from __future__ import annotations

from PySide6.QtWidgets import QInputDialog, QPushButton

from vibrational_finder.ui import language as i18n
from vibrational_finder.plugin_api.analysis import MATCH_SLOT
from vibrational_finder.plugin_api.data import ReferenceSearchRequest
from vibrational_finder.ui.analysis_job_controller import AnalysisJobController


class PluginMatchActionsMixin:
    def _init_plugin_match_actions(self) -> None:
        from vibrational_finder.plugin_host.match_worker_work import MatchWorkerWork

        work = MatchWorkerWork(self.document, self._ensure_background_releases())
        self.plugin_match_job_controller = AnalysisJobController(work, self, lane=self._background_lane)
        controller = self.plugin_match_job_controller
        self._plugin_match_cancel = i18n.caption(QPushButton(self), "Cancel Plugin Match")
        self._plugin_match_cancel.setObjectName("pluginMatchCancel")
        self.statusBar().addPermanentWidget(self._plugin_match_cancel)
        self._plugin_match_cancel.hide()
        self._plugin_match_cancel.clicked.connect(controller.cancel)
        controller.runningChanged.connect(self._plugin_match_cancel.setVisible)
        controller.succeeded.connect(lambda _outcome: self.statusBar().showMessage(
            i18n.tr("Plugin Match saved · Tools → Scientific results"), 10000,
        ))
        controller.failed.connect(lambda message, _details: self._plugin_match_message(f"Plugin Match failed: {message}"))
        controller.cancelled.connect(lambda: self._plugin_match_message("Plugin Match cancelled."))
        controller.stale.connect(lambda _outcome: self._plugin_match_message(
            "Plugin Match was not saved: the project or a required method changed.",
        ))

    def _plugin_match_message(self, message: str) -> None:
        self.statusBar().showMessage(message, 10000)

    def _show_plugin_match(self) -> None:
        if self.plugin_match_job_controller.is_running():
            self._plugin_match_message("A Plugin Match run is already in progress.")
            return
        spectrum = self.active_spectrum()
        if spectrum is None:
            self._plugin_match_message("Plugin Match: select an experimental Raman spectrum first.")
            return
        choices = {
            f"{spec.label} · {spec.method.plugin_id} {spec.method.version}": spec.method
            for spec in self._ensure_background_releases().available()
            if spec.slot == MATCH_SLOT
        }
        if not choices:
            self._plugin_match_message("Plugin Match: install and approve a Match scorer in Plugins → Manage plugins.")
            return
        generation = self.document._generation
        selected, ok = QInputDialog.getItem(
            self, "Plugin Match", "Scorer (local User Library only):", list(choices), 0, False,
        )
        if not ok or selected not in choices:
            return
        text, ok = QInputDialog.getText(
            self, "Plugin Match", "Filter local reference cards by name or formula:",
            text=self.composition_panel.query_edit.text().strip(),
        )
        if not ok:
            return
        if generation is not self.document._generation or spectrum is not self.active_spectrum():
            self._plugin_match_message("Plugin Match was not started: the active spectrum changed.")
            return
        composition = self._composition_query(text, spectrum.kind)
        query = ReferenceSearchRequest(
            text=composition.text, required_elements=composition.required_elements,
            excluded_elements=composition.excluded_elements,
        )
        controller = self.plugin_match_job_controller
        try:
            request = controller.analysis_controller.make_request(choices[selected], spectrum.id, query)
        except (OSError, ValueError, RecursionError) as exc:
            self._plugin_match_message(f"Plugin Match could not start: {exc}")
            return
        self._plugin_match_message("Plugin Match: scoring filtered cards from the local User Library…")
        controller.start(request)
