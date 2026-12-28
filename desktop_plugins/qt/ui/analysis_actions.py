from __future__ import annotations

from dataclasses import replace
from sqlite3 import Error as SQLiteError
from time import monotonic

from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QColorDialog, QPushButton

from vibrational_finder.interface_model.language import tr
from vibrational_finder.core.data_sources import SourceQuery
from vibrational_finder.core.models import SignalKind
from vibrational_finder.interface_model.commands import Command
from vibrational_finder.interface_model.reference_browsing import ENABLED_REFERENCE_SOURCES, reference_card_text, reference_query
from vibrational_finder.services.local_reference_catalog import LocalReferenceCatalog
from vibrational_finder.ui.language import caption

from vibrational_finder.analysis_controller import AnalysisController, AnalysisSearchOutcome
from vibrational_finder.apps import frontend_phases
from vibrational_finder.apps.accepted_phases import accepted_reference, accepted_scope, edit_accepted_phases
from vibrational_finder.models import VibrationalMatchResult
from vibrational_finder.reference_browse_work import ReferenceBrowseController, ReferenceBrowseOutcome, ReferenceBrowseRequest
from vibrational_finder.raman_gain import RamanPeakPriority
from vibrational_finder.plugin_api.frontend import ACCEPT_PHASE, REMOVE_PHASE, RUN_GAIN, RUN_MATCH, STOP_GAIN, FrontendCommand
from vibrational_finder.interface_model.phase_search import (
    MATCH_BAND_SOURCE_LABELS, PEAK_PRIORITY_LABELS, read_options, store_options,
)
from vibrational_finder.ui.analysis_job_controller import AnalysisJobController
from vibrational_finder.ui.auto_search_setup import AutoSearchSetup
from vibrational_finder.ui.reference_card_actions import ReferenceCardActionsMixin
from vibrational_finder.ui.source_management_jobs import SourceManagementJobController
from vibrational_finder.accepted_components_controller import AcceptedComponentsController, REFERENCE_COLORS


def _search_message(count, *, scanned=None, unreadable=0, priority=None, unavailable="", residual=False, bands=None):
    """Retain the display values, never the search outcome or reference database."""
    def render():
        text = tr("Next component — ") if residual else ""
        if not residual and not count and not unavailable and scanned is None:
            text += tr("No candidates found; check the element filters and enabled sources")
        else:
            key = "{n} candidate" if count == 1 and not residual and scanned is None and not unavailable else "{n} candidates"
            text += tr(key).replace("{n}", str(count))
        if scanned is not None:
            text += " · " + tr("{n} cards checked").replace("{n}", f"{scanned:,}")
            if unreadable:
                text += " · " + tr("{n} unreadable").replace("{n}", f"{unreadable:,}")
        if priority:
            text += " · " + tr("Priority: {priority}").replace("{priority}", tr(priority))
        if unavailable:
            text += (" · " if residual or scanned is not None else "; ") + tr("unavailable: {names}").replace("{names}", unavailable)
        if bands is not None:
            text += " · " + (tr(MATCH_BAND_SOURCE_LABELS["confirmed"]) + f" ({bands})" if bands
                             else tr(MATCH_BAND_SOURCE_LABELS["automatic"]))
        return text
    return render


class SpectroscopyAnalysisActionsMixin(ReferenceCardActionsMixin):
    def _init_analysis_actions(self) -> None:
        self._init_reference_card_actions()
        self.analysis_controller = AnalysisController(self.document)
        self.accepted_components_controller = AcceptedComponentsController(self.document)
        lane = self._background_lane
        self.analysis_job_controller = AnalysisJobController(self.analysis_controller, self, lane=lane)
        self.browse_job_controller = AnalysisJobController(
            ReferenceBrowseController(self._apply_reference_browse), self, lane=lane,
        )
        self.phase_jobs = AnalysisJobController(frontend_phases.PhaseAnalysisController(), self, lane=lane)
        self._phase_progress_timer = QTimer(self)
        self._phase_progress_timer.setInterval(200)
        self._phase_progress_timer.timeout.connect(self._refresh_phase_progress)
        self.phase_jobs.runningChanged.connect(self._track_phase_progress)
        self.source_management_job_controller = SourceManagementJobController(
            self.source_settings_panel.manager,
            self,
            lane=lane,
        )
        self.auto_search_setup = AutoSearchSetup(
            lambda: read_options(self.project), lambda values: store_options(self.document, values), self,
        )
        self.auto_search_setup.matchRankerChanged.connect(self.phase_jobs.cancel)
        self.composition_panel.query_edit.textChanged.connect(self._cancel_reference_browse)
        self.composition_panel.reference_source.currentIndexChanged.connect(self._invalidate_reference_browse)
        self.source_settings_panel.sourcesChanged.connect(self._analysis_sources_changed)
        self.source_settings_panel.installZipRequested.connect(
            lambda name, key, path: self._start_source_operation(name, "install_rds" if name == "OpenSpecy" else "install_zip", (key, path))
        )
        self.source_settings_panel.updateRequested.connect(
            lambda name, package: self._start_source_operation(name, "update", package or None)
        )
        self.source_settings_panel.clearCacheRequested.connect(
            lambda name: self._start_source_operation(name, "clear")
        )
        self.source_settings_panel.buildIndexRequested.connect(
            lambda name: self._start_source_operation(name, "build_index")
        )
        self.source_settings_panel.clearIndexRequested.connect(
            lambda name: self._start_source_operation(name, "clear_index")
        )
        self.source_settings_panel.cancelOperationRequested.connect(self.source_management_job_controller.cancel)
        self.source_management_job_controller.pending.connect(self.source_settings_panel.set_operation_pending)
        self.source_management_job_controller.succeeded.connect(self._source_operation_succeeded)
        self.source_management_job_controller.failed.connect(
            lambda name, operation, message, _details: self.source_settings_panel.set_operation_failed(
                name, operation, message
            )
        )
        self.source_management_job_controller.cancelled.connect(self.source_settings_panel.set_operation_cancelled)
        self.analysis_job_controller.pending.connect(lambda _request: self.candidate_workspace.set_pending())
        self.analysis_job_controller.succeeded.connect(self._ordinary_search_succeeded)
        self.analysis_job_controller.failed_for_request.connect(self._analysis_failed)
        self.analysis_job_controller.cancelled.connect(self.candidate_workspace.set_cancelled)
        self.analysis_job_controller.stale.connect(
            lambda outcome: self._analysis_failed(
                outcome.request,
                self.analysis_controller.match_ranker_issue(outcome.request)
                or "Results became stale after the project changed",
            )
        )
        self.browse_job_controller.pending.connect(lambda _request: self.candidate_workspace.set_browse_pending())
        self.browse_job_controller.cancelled.connect(lambda: self.candidate_workspace.finish_browse("Database search cancelled"))
        self.browse_job_controller.failed.connect(
            lambda message, _details: self.candidate_workspace.finish_browse(tr("Database search failed: {message}").replace("{message}", message))
        )
        self.phase_jobs.pending.connect(lambda request: self.candidate_workspace.set_pending(
            gain=request.command.action_id == RUN_GAIN,
        ))
        self.candidate_workspace.stop_gain_button.clicked.connect(self._stop_gain)
        self.phase_jobs.succeeded.connect(self._phase_completed)
        self.phase_jobs.failed.connect(lambda message, _details: self._phase_failed(message))
        self.phase_jobs.cancelled.connect(self.candidate_workspace.set_cancelled)
        self.phase_jobs.stale.connect(lambda _outcome: self._phase_failed("Results became stale after the project changed"))
        self._reference_browse = None
        self._browse_more = caption(QPushButton(), "More references")
        self._browse_more.clicked.connect(self._next_reference_page)
        self._browse_more.hide()
        self.candidate_workspace.layout().addWidget(self._browse_more)
        self._refresh_reference_sources()
        self._refresh_candidate_workspace()
        self._refresh_accepted_components_workspace()

    @property
    def _search_mode(self) -> str:
        return self.document.analysis_mode

    def _set_search_mode(self, mode: str, *, redraw: bool = True) -> None:
        if mode != "search" and getattr(self, "_reference_browse", None) is not None:
            self._invalidate_reference_browse()
        labels_changed = (self._search_mode == "bands") != (mode == "bands")
        self.document.set_analysis_mode(mode)
        self.top_toolbar.set_search_mode(mode)
        self.composition_panel.set_search_mode(mode)
        if labels_changed and redraw:
            self._redraw_active_spectrum(preserve_view=True)

    def _show_auto_search_setup(self) -> None:
        if self.auto_search_setup.isVisible():
            self.auto_search_setup.hide()
            return
        kind = SignalKind.RAMAN
        try:
            count = self.source_catalog.local_reference_card_count(kind)
        except (OSError, SQLiteError):
            count = None
        self.auto_search_setup.show_below(self.top_toolbar.match_button, count)

    def _search_candidates_in_current_mode(self, query_text: str = "") -> None:
        self.desktop_commands.invoke("elements", Command.SEARCH_CURRENT, query_text)

    def _browse_reference_sources(self, query_text: str = "") -> None:
        self._cancel_analysis_jobs()
        self._clear_candidate_preview()
        self._reference_browse = None
        self._browse_more.hide()
        catalog = self._new_reference_catalog()
        scope = self.composition_panel.reference_source.currentData() or ENABLED_REFERENCE_SOURCES
        self.browse_job_controller.start(ReferenceBrowseRequest(catalog, scope, reference_query(query_text, self.element_states)))

    def _new_reference_catalog(self):
        return LocalReferenceCatalog(project=self.project, settings=self.source_settings_panel.source_settings)

    def _refresh_reference_sources(self):
        catalog = self._new_reference_catalog()
        rows = self.source_settings_panel.source_settings.rows(inspect=False)
        self.composition_panel.set_reference_sources(catalog.sources(managed_rows=rows))

    def _next_reference_page(self):
        outcome = self._reference_browse
        if outcome is None or not outcome.search.next_cursor or self.browse_job_controller.is_running():
            return
        request = outcome.request
        query = reference_query(self.composition_panel.query_edit.text(), self.element_states)
        scope = self.composition_panel.reference_source.currentData()
        if request.source_id != scope or replace(request.query, cursor=None) != query:
            self._browse_reference_sources(query.text)
            return
        self._cancel_reference_jobs()
        self._clear_candidate_preview()
        self._browse_more.hide()
        self.browse_job_controller.start(replace(request, catalog=self._new_reference_catalog(),
                                                query=replace(query, cursor=outcome.search.next_cursor)))

    def _apply_reference_browse(self, outcome: ReferenceBrowseOutcome) -> bool:
        if self._search_mode != "search" or outcome.request.catalog.project is not self.project:
            self.candidate_workspace.finish_browse("Database search cancelled")
            return False
        self._reference_browse = outcome
        self.candidate_workspace.finish_browse()
        self.candidate_workspace.set_records(outcome.records, reference_candidates=outcome.candidates)
        self._browse_more.setVisible(bool(outcome.search.next_cursor))
        if outcome.search.warnings:
            count = len(outcome.records)
            key = "{n} reference" if count == 1 else "{n} references"
            names = ", ".join(outcome.search.warnings)
            self.candidate_workspace.status_label.set_message(
                lambda: tr(key).replace("{n}", str(count)) + "; " + tr("unavailable: {names}").replace("{names}", names)
            )
        elif not outcome.records:
            self.candidate_workspace.status_label.set_message(lambda: tr("No references found; check the name and element filters"))
        return True

    def _cancel_reference_browse(self, *_args) -> None:
        self.browse_job_controller.cancel()

    def _invalidate_reference_browse(self, *_args):
        self._cancel_reference_browse()
        if self._reference_browse is not None:
            self._reference_browse = None
            self.candidate_workspace.set_records([])
        self._browse_more.hide()
        self._clear_candidate_preview()

    def start_match(self, query_text: str | None = None, *, auto_match: bool | None = None) -> None:
        self.map_tabs.setCurrentIndex(0)
        self._cancel_analysis_jobs()
        self._clear_candidate_preview()
        spectrum = self.active_spectrum()
        if spectrum is None:
            self.candidate_workspace.set_unavailable("Select a Raman spectrum first")
            return
        text = self._phase_query_text(query_text)
        if self._search_mode != "bands":
            self._set_search_mode("auto")
            self._start_phase(spectrum, RUN_MATCH, query=reference_query(text, self.element_states))
            return
        sources = self.source_catalog.enabled_handles(spectrum.kind)
        query = self._composition_query(text, spectrum.kind)
        try:
            request = self.analysis_controller.make_band_search_request(spectrum.id, sources, query)
        except ValueError as exc:
            self.candidate_workspace.set_unavailable(str(exc))
            return
        self.analysis_job_controller.start(request)

    def _phase_query_text(self, query_text):
        return self.composition_panel.query_edit.text().strip() if query_text is None else str(query_text).strip()

    def _start_phase(self, spectrum, action, *, query=None, target=None, supplied=None):
        command = FrontendCommand(action, self.document.revision, targets=(target,) if target else (), reference_query=query)
        catalog = self._new_reference_catalog()
        try:
            request = frontend_phases.PhaseRequest.capture(
                self.document, spectrum, command, lambda: catalog, supplied=supplied,
            )
        except ValueError as exc:
            self._phase_failed(str(exc))
            return
        self.phase_jobs.start(request)

    def _composition_query(self, text: str, kind: SignalKind) -> SourceQuery:
        return SourceQuery(
            text=str(text).strip(),
            kind=kind,
            required_elements=frozenset(item for item, state in self.element_states.items() if state == "required"),
            excluded_elements=frozenset(item for item, state in self.element_states.items() if state == "excluded"),
        )

    def start_residual_search(self, query_text: str | None = None, *, automatic: bool = False) -> None:
        self._cancel_analysis_jobs()
        self._clear_candidate_preview()
        spectrum = self.active_spectrum()
        if spectrum is None:
            self.candidate_workspace.set_unavailable("Select a Raman spectrum first")
            return
        self._set_search_mode("auto")
        query = reference_query(self._phase_query_text(query_text), self.element_states)
        self._start_phase(spectrum, RUN_GAIN, query=query)

    def _stop_gain(self):
        spectrum = self.active_spectrum()
        if spectrum is not None:
            self._cancel_analysis_jobs()
            self._clear_candidate_preview()
            self._start_phase(spectrum, STOP_GAIN)

    def _track_phase_progress(self, running):
        if running:
            self._phase_started = monotonic()
            self._phase_progress_timer.start()
        else:
            self._phase_progress_timer.stop()

    def _refresh_phase_progress(self):
        snapshot = self.phase_jobs.task_snapshot()
        if not snapshot or not snapshot.progress.message:
            return
        progress = snapshot.progress
        text = tr(progress.message)
        if progress.total:
            text += f" · {progress.completed} / {progress.total}"
        elapsed = int(monotonic() - self._phase_started)
        text += f" · {elapsed // 60}:{elapsed % 60:02d}"
        label = self.candidate_workspace.status_label
        if text != label.text():
            label.setText(text)

    def _phase_completed(self, outcome):
        if outcome.request.command.action_id == STOP_GAIN:
            self._set_search_mode("search")
        self._refresh_candidate_workspace()
        self._refresh_accepted_components_workspace()
        if outcome.request.command.action_id in (ACCEPT_PHASE, REMOVE_PHASE):
            self._fit_phase_deconvolution()
        self._redraw_active_spectrum(preserve_view=True)
        if outcome.message:
            self.candidate_workspace.status_label.setText(tr(outcome.message))
        self._start_next_card_accept()

    def _phase_failed(self, message):
        self.candidate_workspace.set_failed(message)
        self._start_next_card_accept()

    def _refresh_candidate_workspace(self, *, prepare_gain: bool = True) -> None:
        spectrum = self.document.active_spectrum("candidates")
        profile = self.project.profile_states.get(spectrum.id) if spectrum is not None else None
        self.candidate_workspace.set_phase_results(profile, self.project.candidate_colors)

    def _analysis_failed(self, request, message: str, _details: str = "") -> None:
        token = getattr(request, "search_request", request).token
        if self.project.active_spectrum_key == token.spectrum_id:
            self.candidate_workspace.set_failed(message)

    def _ordinary_search_succeeded(self, outcome: AnalysisSearchOutcome) -> None:
        spectrum = self.active_spectrum()
        if spectrum is None or spectrum.id != outcome.request.token.spectrum_id:
            return
        self._refresh_candidate_workspace()
        result = getattr(outcome, "result", None)
        failures = getattr(result, "source_failures", {})
        count = self.candidate_workspace.table.rowCount()
        scanned = getattr(result, "scanned_records", None)
        checked = scanned is not None and (scanned or failures)
        options = outcome.request.options
        if checked or failures or not count or options.primary_raman:
            bands = len(outcome.request.observed_bands or ()) if options.primary_raman else None
            priority = (PEAK_PRIORITY_LABELS[options.peak_priority.value]
                        if checked and options.peak_priority is not RamanPeakPriority.OFF else None)
            label = self.candidate_workspace.status_label
            label.set_message(_search_message(
                count, scanned=scanned if checked else None, unreadable=getattr(result, "unreadable_records", 0),
                priority=priority, unavailable=", ".join(sorted(failures)), bands=bands,
            ))
            if checked or options.primary_raman:
                self.statusBar().showMessage(label.text(), 5000)
        else:
            self.statusBar().showMessage(tr("Search complete — {n} candidates").replace("{n}", str(count)), 5000)

    def accept_candidate(self, candidate_key: str) -> None:
        result = self.candidate_workspace.result_for_key(candidate_key, align_for_gain=False)
        spectrum = self.active_spectrum()
        if result is None:
            self._queue_card_accept(candidate_key)
            return
        if spectrum is None:
            self._commit_working_reference(result)
            return
        profile = self.project.profile_states.get(spectrum.id)
        target = frontend_phases.selection_target(profile, ACCEPT_PHASE, candidate_key)
        if target is not None:
            self._cancel_analysis_jobs()
            self._clear_candidate_preview()
            self._start_phase(spectrum, ACCEPT_PHASE, target=target)

    def _commit_working_reference(self, result: VibrationalMatchResult) -> None:
        self._cancel_card_preview()
        self._preview_result = None
        self._reference_preview = None
        added = self.accepted_components_controller.add_working_reference(result)
        self._refresh_accepted_components_workspace()
        self.right_tabs.setCurrentWidget(self.composition_panel)
        self._redraw_active_spectrum(preserve_view=not added)
        self.statusBar().showMessage(tr("Reference added to working set") if added else tr("Reference already selected"), 3000)

    def _commit_accepted_candidate(self, spectrum_id: str, result: VibrationalMatchResult) -> None:
        spectrum = self.active_spectrum()
        if spectrum is not None and spectrum.id == spectrum_id:
            self._clear_candidate_preview()
            self._start_phase(spectrum, ACCEPT_PHASE, supplied=result)

    def _refresh_accepted_components_workspace(self) -> None:
        spectrum = self.active_spectrum()
        profile = self.project.profile_states.get(spectrum.id) if spectrum is not None else None
        colors = self.project.candidate_colors
        colored = {
            item.candidate.key: colors.get(item.candidate.key, REFERENCE_COLORS[0])
            for state in self.project.profile_states.values()
            for item in state.selected_results
        }
        if spectrum is None:
            colored = {item.candidate.key: colors.get(item.candidate.key, REFERENCE_COLORS[0])
                       for item in self.project.working_references}
        self.candidate_workspace.set_accepted_colors(colored)
        self._refresh_plot_settings_profile()
        if spectrum is None:
            self.accepted_components_workspace.set_components(
                self.project.working_references, self.project.visible_working_reference_keys, colors, scored=False,
            )
            return
        if profile is None:
            self.accepted_components_workspace.set_components([], set(), self.project.candidate_colors)
            return
        self.accepted_components_workspace.set_components(
            profile.selected_results,
            profile.visible_selected_candidate_keys,
            self.project.candidate_colors,
        )

    def _change_component_color(self, key: str) -> None:
        scope = accepted_scope(self.document)
        current = QColor(self.project.candidate_colors.get(key, REFERENCE_COLORS[0]))
        color = QColorDialog.getColor(current, self, tr("Select reference color"))
        if scope != accepted_scope(self.document):
            return
        if color.isValid() and self._edit_accepted(Command.RESULT_COLOR, (accepted_reference(key),), {"color": color.name()}):
            self._refresh_phase_subtraction_rows()
            self._refresh_accepted_components_workspace()
            self._redraw_active_spectrum(preserve_view=True)

    def _edit_accepted(self, action, targets, parameters) -> bool:
        try:
            return edit_accepted_phases(self.document, action, targets, parameters)
        except ValueError as exc:
            self.statusBar().showMessage(tr(str(exc)), 5000)
            return False

    def _set_component_visible(self, key: str, visible: bool) -> None:
        if self._edit_accepted(
            Command.SET_RESULT_VISIBLE, (accepted_reference(key),), {"visible": visible},
        ):
            self._refresh_accepted_components_workspace()
            self._redraw_active_spectrum(preserve_view=True)

    def _remove_component(self, key: str) -> None:
        spectrum = self.active_spectrum()
        if spectrum is not None:
            profile = self.project.profile_states.get(spectrum.id)
            target = frontend_phases.selection_target(profile, REMOVE_PHASE, key)
            if target is not None:
                self._cancel_analysis_jobs()
                self._clear_candidate_preview()
                self._start_phase(spectrum, REMOVE_PHASE, target=target)
        elif self.accepted_components_controller.remove(None, key):
            self._clear_candidate_preview()
            self._refresh_accepted_components_workspace()
            self._redraw_active_spectrum(preserve_view=True)

    def _clear_components(self) -> None:
        spectrum = self.active_spectrum()
        if not self._edit_accepted(Command.CLEAR_RESULTS, (), {}):
            return
        if spectrum is not None:
            self._refresh_after_component_removal()
        else:
            self._cancel_reference_jobs()
            self._preview_result = None
            self._refresh_accepted_components_workspace()
            self._redraw_active_spectrum(preserve_view=True)

    def _refresh_after_component_removal(self) -> None:
        self._cancel_analysis_jobs()
        self._fit_phase_deconvolution()
        self._refresh_candidate_workspace()
        self._refresh_accepted_components_workspace()
        self._redraw_active_spectrum(preserve_view=True)

    def _show_source_settings(self, *, plugins=False) -> None:
        selector = self.source_settings_panel.source_filter
        if plugins or selector.currentData() == "plugin":
            selector.setCurrentIndex(selector.findData("plugin" if plugins else "main"))
        self.source_settings_panel.ensure_populated()
        self.source_settings_dialog.show()
        self.source_settings_dialog.raise_()
        self.source_settings_dialog.activateWindow()

    def _analysis_sources_changed(self) -> None:
        self._cancel_analysis_jobs()
        self._card_cache.clear()
        self._invalidate_reference_browse()
        self._refresh_reference_sources()

    def _start_source_operation(self, name: str, operation: str, package_key: str | tuple[str, str] | None = None) -> None:
        self._analysis_sources_changed()
        self.source_management_job_controller.start(name, operation, package_key)

    def _source_operation_succeeded(self, name: str, operation: str, result: object) -> None:
        from vibrational_finder.services.source_management import source_operation_message

        message = source_operation_message(name, operation, result)
        self.source_settings_panel.set_operation_succeeded(name, operation, message)
        self.statusBar().showMessage(message, 5000)

    def _cancel_analysis_jobs(self) -> None:
        self.analysis_job_controller.cancel()
        self._cancel_reference_browse()
        self.phase_jobs.cancel()
        self._cancel_reference_jobs()

    def _analysis_project_replaced(self) -> None:
        self._dismiss_selection_menus()
        self._preview_result = None
        self._reference_preview = None
        self.reference_card_details.setText(reference_card_text(None))
        self._card_cache.clear()
        self._reference_browse = None
        self._browse_more.hide()
        self._cancel_analysis_jobs()
        self.source_management_job_controller.cancel()
        self.source_catalog = self.source_catalog.for_project(self.project)
        self.source_settings_panel.set_catalog(self.source_catalog, refresh=False)
        self._refresh_reference_sources()
        self.source_management_job_controller.manager = self.source_settings_panel.manager
        self._restore_composition_filter_from_project()
        self.analysis_controller = AnalysisController(self.document)
        self.accepted_components_controller = AcceptedComponentsController(self.document)
        self.analysis_job_controller.analysis_controller = self.analysis_controller
        self.phase_jobs.analysis_controller = frontend_phases.PhaseAnalysisController()
        self._set_search_mode(self.document.analysis_mode, redraw=False)

    def _shutdown_analysis_jobs(self) -> None:
        if hasattr(self, "analysis_job_controller"):
            self._cancel_analysis_jobs()
            self.source_management_job_controller.cancel()
            self.analysis_job_controller.shutdown()
        if hasattr(self, "phase_jobs"):
            self.phase_jobs.shutdown()
        if hasattr(self, "browse_job_controller"):
            self.browse_job_controller.shutdown()
        if hasattr(self, "source_management_job_controller"):
            self.source_management_job_controller.shutdown()
        if hasattr(self, "card_preview_jobs"):
            self.card_preview_jobs.shutdown()
            self.card_accept_jobs.shutdown()
            self.card_export_jobs.shutdown()
