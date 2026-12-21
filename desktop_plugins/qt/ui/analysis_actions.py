from __future__ import annotations

from sqlite3 import Error as SQLiteError

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QColorDialog

from vibrational_finder.interface_model.language import tr
from vibrational_finder.core.data_sources import SourceQuery
from vibrational_finder.core.models import SignalKind
from vibrational_finder.interface_model.commands import Command

from vibrational_finder.analysis_controller import AnalysisController, AnalysisSearchOutcome
from vibrational_finder.gain_work import GainEvidenceCache, GainTableController, GainTableOutcome, GainTableRequest, snapshot_gain
from vibrational_finder.models import VibrationalMatchResult
from vibrational_finder.profile_state import SavedGain
from vibrational_finder.reference_browse_work import ReferenceBrowseController, ReferenceBrowseOutcome, ReferenceBrowseRequest
from vibrational_finder.raman_gain import GainWindow, RamanPeakPriority
from vibrational_finder.services.candidate_search_service import CandidateSearchOptions
from vibrational_finder.ui.analysis_job_controller import AnalysisJobController
from vibrational_finder.ui.auto_search_setup import AutoSearchSetup, MATCH_BAND_SOURCE_LABELS, PEAK_PRIORITY_LABELS
from vibrational_finder.ui.reference_card_actions import ReferenceCardActionsMixin
from vibrational_finder.ui.source_management_jobs import SourceManagementJobController
from vibrational_finder.accepted_components_controller import AcceptedComponentsController, REFERENCE_COLORS
from vibrational_finder.residual_search import (
    ResidualSearchController,
    ResidualSearchOutcome,
    ResidualSearchUnavailable,
    build_residual_request,
)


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
        self._gain_cache = GainEvidenceCache()
        self._gain_table_request: GainTableRequest | None = None
        self.residual_search_controller = ResidualSearchController(self.analysis_controller, self._gain_cache)
        self.residual_job_controller = AnalysisJobController(self.residual_search_controller, self, lane=lane)
        self.gain_table_job_controller = AnalysisJobController(
            GainTableController(self._gain_cache, self._apply_gain_table), self, lane=lane,
        )
        self.source_management_job_controller = SourceManagementJobController(
            self.source_settings_panel.manager,
            self,
            lane=lane,
        )
        self.auto_search_setup = AutoSearchSetup(self.workspace_preferences.settings, self)
        self.auto_search_setup.matchRankerChanged.connect(self.analysis_job_controller.cancel)
        self.composition_panel.query_edit.textChanged.connect(self._cancel_reference_browse)
        self.source_settings_panel.sourcesChanged.connect(self._analysis_sources_changed)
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
        self.residual_job_controller.pending.connect(lambda _request: self.candidate_workspace.set_pending(gain=True))
        self.residual_job_controller.succeeded.connect(self._residual_search_succeeded)
        self.residual_job_controller.failed_for_request.connect(self._analysis_failed)
        self.residual_job_controller.cancelled.connect(self.candidate_workspace.set_cancelled)
        self.residual_job_controller.stale.connect(
            lambda outcome: self._analysis_failed(outcome.request, "Next-component results became stale")
        )
        self.gain_table_job_controller.failed_for_request.connect(self._gain_table_failed)
        self._browse_sources_by_key: dict[str, object] = {}
        self._refresh_candidate_workspace()
        self._refresh_accepted_components_workspace()

    @property
    def _search_mode(self) -> str:
        return self.document.analysis_mode

    def _set_search_mode(self, mode: str, *, redraw: bool = True) -> None:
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
        kind = SignalKind.RAMAN
        sources = self.source_catalog.enabled_handles(kind)
        if not sources:
            self._browse_sources_by_key.clear()
            self.candidate_workspace.set_unavailable("No enabled reference source is available")
            return
        query = self._composition_query(query_text, kind)
        self.browse_job_controller.start(ReferenceBrowseRequest(sources, query))

    def _apply_reference_browse(self, outcome: ReferenceBrowseOutcome) -> bool:
        if self._search_mode != "search" or outcome.request.sources[0].catalog is not self.source_catalog:
            self.candidate_workspace.finish_browse("Database search cancelled")
            return False
        self._browse_sources_by_key = outcome.source_by_key
        self.candidate_workspace.finish_browse()
        self.candidate_workspace.set_records(outcome.records)
        if outcome.unavailable:
            count = len(outcome.records)
            key = "{n} reference" if count == 1 else "{n} references"
            names = ", ".join(outcome.unavailable)
            self.candidate_workspace.status_label.set_message(
                lambda: tr(key).replace("{n}", str(count)) + "; " + tr("unavailable: {names}").replace("{names}", names)
            )
        elif not outcome.records:
            self.candidate_workspace.status_label.set_message(lambda: tr("No references found; check the name and element filters"))
        return True

    def _cancel_reference_browse(self, *_args) -> None:
        self.browse_job_controller.cancel()

    def start_match(self, query_text: str | None = None, *, auto_match: bool | None = None) -> None:
        self._cancel_analysis_jobs()
        self._clear_candidate_preview()
        spectrum = self.active_spectrum()
        if spectrum is None:
            self.candidate_workspace.set_unavailable("Select a Raman spectrum first")
            return
        text = self.candidate_workspace.query_edit.text().strip() if query_text is None else str(query_text).strip()
        profile = self.project.profile_states.get(spectrum.id)
        if self._search_mode == "auto" and profile is not None and profile.selected_results:
            self.start_residual_search(text, automatic=True)
            return
        staged_match = self._search_mode in {"auto", "bands"} if auto_match is None else auto_match
        primary_match = staged_match and self._search_mode == "auto"
        use_confirmed = primary_match and self.auto_search_setup.use_confirmed_bands
        if use_confirmed and not self.project.sample_bands.get(spectrum.id):
            self.candidate_workspace.set_unavailable(
                "No confirmed Raman bands. Add bands or use Apply detected in Band search, "
                "or choose Automatic band detection in Identify compounds settings."
            )
            return
        sources = self.source_catalog.enabled_handles(spectrum.kind)
        if not sources:
            self.candidate_workspace.set_unavailable("No enabled source is available for this spectrum")
            return
        query = self._composition_query(text, spectrum.kind)
        if self._search_mode == "bands" and staged_match:
            try:
                request = self.analysis_controller.make_band_search_request(spectrum.id, sources, query)
            except ValueError as exc:
                self.candidate_workspace.set_unavailable(str(exc))
                return
            self.analysis_job_controller.start(request)
            return
        request = self.analysis_controller.make_request(
            spectrum.id,
            sources,
            query,
            CandidateSearchOptions(
                auto_match=staged_match,
                primary_raman=primary_match,
                candidate_gate=lambda candidate: query.allows_formula(candidate.formula),
                peak_priority=self.auto_search_setup.peak_priority
                if primary_match and spectrum.kind == SignalKind.RAMAN
                else RamanPeakPriority.OFF,
                match_ranker=self.auto_search_setup.match_ranker if primary_match else None,
            ),
            use_sample_bands=use_confirmed or not staged_match or self._search_mode == "bands",
        )
        self.analysis_job_controller.start(request)

    def _composition_query(self, text: str, kind: SignalKind) -> SourceQuery:
        return SourceQuery(
            text=str(text).strip(),
            kind=kind,
            required_elements=frozenset(item for item, state in self.element_states.items() if state == "required"),
            excluded_elements=frozenset(item for item, state in self.element_states.items() if state == "excluded"),
        )

    def start_residual_search(self, query_text: str | None = None, *, automatic: bool = False) -> None:
        self._cancel_analysis_jobs()
        spectrum = self.active_spectrum()
        if spectrum is None:
            self.candidate_workspace.set_unavailable("Select a Raman spectrum first")
            return
        sources = self.source_catalog.enabled_handles(spectrum.kind)
        if not sources:
            self.candidate_workspace.set_unavailable("No enabled source is available for next-component search")
            return
        text = self.candidate_workspace.query_edit.text().strip() if query_text is None else query_text
        query = self._composition_query(text, spectrum.kind)
        profile = self.project.profile_states.get(spectrum.id)
        gain = snapshot_gain(profile) if automatic else None
        if automatic and gain is None:
            self.candidate_workspace.set_failed("Stable Raman bands could not be evaluated for the accepted references")
            return
        options = CandidateSearchOptions(auto_match=automatic, candidate_gate=lambda candidate: query.allows_formula(candidate.formula))
        if gain is not None:
            options.peak_priority = self.auto_search_setup.peak_priority
        try:
            request = build_residual_request(
                self.analysis_controller,
                spectrum.id,
                sources,
                query,
                options,
                gain_input=gain,
            )
        except ResidualSearchUnavailable as exc:
            self.candidate_workspace.set_failed(str(exc))
            return
        self.residual_job_controller.start(request)

    def _residual_search_succeeded(self, outcome: ResidualSearchOutcome) -> None:
        spectrum = self.active_spectrum()
        request = outcome.request
        if spectrum is None or spectrum.id != request.search_request.token.spectrum_id:
            return
        self._cancel_gain_table()
        profile = self.project.profile_states.get(spectrum.id)
        options = request.search_request.options
        matching = options.matching_options
        self._set_candidate_gain_context(
            profile, request.evidence_bands, position_only=matching.position_only,
            gain_window=matching.gain_window, peak_priority=options.peak_priority,
            refresh_scores=False,
        )
        self.candidate_workspace.set_residual_results(
            profile.residual_results if profile is not None else [], position_only=matching.position_only,
        )
        result = outcome.result
        failures = getattr(result, "source_failures", {})
        scanned = getattr(result, "scanned_records", None)
        if scanned is not None or failures:
            self.candidate_workspace.status_label.set_message(_search_message(
                self.candidate_workspace.table.rowCount(), residual=True, scanned=scanned,
                unreadable=getattr(result, "unreadable_records", 0), unavailable=", ".join(sorted(failures)),
                priority=PEAK_PRIORITY_LABELS[options.peak_priority] if options.peak_priority is not RamanPeakPriority.OFF else None,
            ))

    def _refresh_candidate_workspace(self, *, prepare_gain: bool = True) -> None:
        self._cancel_gain_table()
        spectrum = self.document.active_spectrum("candidates")
        profile = self.project.profile_states.get(spectrum.id) if spectrum is not None else None
        automatic = self._search_mode == "auto" and profile is not None and bool(profile.selected_results)
        saved = profile.saved_gain if automatic else None
        ranked = bool(automatic and (profile.residual_results or (saved and saved.ranked)))
        if ranked:
            bands = saved.bands if saved is not None else profile.residual_results[0].observed_bands
            window = saved.window if saved is not None else GainWindow.from_coordinates(spectrum.x)
            self._set_candidate_gain_context(
                profile, bands, position_only=True, gain_window=window,
                peak_priority=saved.priority if saved is not None else RamanPeakPriority.OFF,
                refresh_scores=False,
            )
            self.candidate_workspace.set_residual_results(profile.residual_results, position_only=True)
            return
        if saved is not None:
            self._set_candidate_gain_context(
                profile, saved.bands, position_only=True, gain_window=saved.window,
                peak_priority=saved.priority, prepared_matches=saved.matches, refresh_scores=False,
            )
        else:
            self._set_candidate_gain_context(profile, refresh_scores=False)
        self.candidate_workspace.set_results(profile.results if profile is not None else [])
        work = snapshot_gain(profile) if automatic and saved is None and prepare_gain else None
        if work is None:
            return
        accepted = {item.candidate.key for item in profile.selected_results}
        refs = tuple(
            (item.candidate.key, tuple(band.position for band in item.reference_bands))
            for item in profile.results
            if item.candidate.key not in accepted and item.reference_bands
        )
        request = GainTableRequest(work, refs)
        self._gain_table_request = request
        self.gain_table_job_controller.start(request)

    def _cancel_gain_table(self) -> None:
        self._gain_table_request = None
        self.gain_table_job_controller.cancel()

    def _apply_gain_table(self, outcome: GainTableOutcome) -> bool:
        if self._gain_table_request is not outcome.request or self._search_mode != "auto":
            return False
        spectrum = self.active_spectrum()
        if spectrum is None or spectrum.id != outcome.request.input.spectrum.id:
            return False
        self._gain_table_request = None
        profile = self.project.profile_states.get(spectrum.id)
        if profile is None or profile.processing.revision != outcome.request.input.key.processing_revision:
            return False
        evidence = outcome.evidence
        profile.saved_gain = SavedGain(
            evidence.bands, evidence.window, self.auto_search_setup.peak_priority, outcome.matches,
            available=evidence.available,
        )
        self.document.mark_changed()
        self._set_candidate_gain_context(
            profile, evidence.bands, position_only=True, gain_window=evidence.window,
            prepared_matches=outcome.matches,
        )
        if self._preview_result is not None and not profile.residual_results:
            self.preview_candidate(self._preview_result.candidate.key)
        return True

    def _gain_table_failed(self, request: GainTableRequest, message: str, _details: str) -> None:
        if request is self._gain_table_request:
            self._gain_table_request = None
            self.candidate_workspace.score_mode_label.setText(tr("Gain unavailable"))
            self.candidate_workspace.status_label.setText(message)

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
            priority = (PEAK_PRIORITY_LABELS[options.peak_priority]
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
        spectrum = self.active_spectrum()
        result = self.candidate_workspace.result_for_key(candidate_key)
        if result is None:
            self._queue_card_accept(candidate_key)
            return
        if spectrum is None:
            self._commit_working_reference(result)
        else:
            self._commit_accepted_candidate(spectrum.id, result)

    def _commit_working_reference(self, result: VibrationalMatchResult) -> None:
        self._cancel_card_preview()
        self._preview_result = None
        added = self.accepted_components_controller.add_working_reference(result)
        self._refresh_accepted_components_workspace()
        self.right_tabs.setCurrentWidget(self.composition_panel)
        self._redraw_active_spectrum(preserve_view=not added)
        self.statusBar().showMessage(tr("Reference added to working set") if added else tr("Reference already selected"), 3000)

    def _commit_accepted_candidate(self, spectrum_id: str, result: VibrationalMatchResult) -> None:
        self._cancel_card_preview()
        self._preview_result = None
        added = self.accepted_components_controller.add(spectrum_id, result)
        if added and self._search_mode == "auto":
            self._refresh_candidate_workspace()
        elif added:
            self._set_candidate_gain_context(self.project.profile_states.get(spectrum_id))
        if added:
            self._fit_phase_deconvolution()
        self._refresh_accepted_components_workspace()
        self.right_tabs.setCurrentWidget(self.composition_panel)
        self._redraw_active_spectrum(preserve_view=True)
        self.statusBar().showMessage(tr("Component accepted") if added else tr("Component already accepted"), 3000)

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
        spectrum = self.active_spectrum()
        generation = self.document._generation
        current = QColor(self.project.candidate_colors.get(key, REFERENCE_COLORS[0]))
        color = QColorDialog.getColor(current, self, tr("Select reference color"))
        if generation is not self.document._generation or spectrum is not self.active_spectrum():
            return
        if color.isValid() and self.accepted_components_controller.set_color(
            spectrum.id if spectrum is not None else None, key, color.name(),
        ):
            self._refresh_phase_subtraction_rows()
            self._refresh_accepted_components_workspace()
            self._redraw_active_spectrum(preserve_view=True)

    def _set_candidate_gain_context(
        self, profile, evidence=None, *, position_only=False, gain_window=None,
        peak_priority=None, prepared_matches=None, refresh_scores=True,
    ) -> None:
        selected = profile.selected_results if profile is not None else ()
        gain_bands = list(evidence) if position_only and evidence is not None else None
        if evidence is None and selected:
            if self._search_mode != "auto" and any(result.observed_bands for result in selected):
                evidence = profile.cumulative_unassigned_bands
        self.candidate_workspace.set_gain_context(
            (band.position for band in evidence) if evidence is not None else None,
            (result.candidate.key for result in selected),
            gain_bands=gain_bands,
            gain_window=gain_window,
            peak_priority=(peak_priority if peak_priority is not None
                           else self.auto_search_setup.peak_priority if self._search_mode == "auto"
                           else RamanPeakPriority.OFF),
            prepared_matches=prepared_matches, refresh_scores=refresh_scores,
        )

    def _set_component_visible(self, key: str, visible: bool) -> None:
        spectrum = self.active_spectrum()
        if self.accepted_components_controller.set_visible(spectrum.id if spectrum else None, key, visible):
            self._refresh_accepted_components_workspace()
            self._redraw_active_spectrum(preserve_view=True)

    def _remove_component(self, key: str) -> None:
        spectrum = self.active_spectrum()
        if not self.accepted_components_controller.remove(spectrum.id if spectrum else None, key):
            return
        if spectrum is not None:
            self._refresh_after_component_removal()
        else:
            self._clear_candidate_preview()
            self._refresh_accepted_components_workspace()
            self._redraw_active_spectrum(preserve_view=True)

    def _clear_components(self) -> None:
        spectrum = self.active_spectrum()
        if not self.accepted_components_controller.clear(spectrum.id if spectrum else None):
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
        if self._search_mode == "auto":
            self._refresh_candidate_workspace()
        else:
            spectrum = self.active_spectrum()
            self._set_candidate_gain_context(self.project.profile_states.get(spectrum.id) if spectrum else None)
        self._refresh_accepted_components_workspace()
        self._redraw_active_spectrum(preserve_view=True)

    def _show_source_settings(self) -> None:
        self.source_settings_panel.ensure_populated()
        self.source_settings_dialog.show()
        self.source_settings_dialog.raise_()
        self.source_settings_dialog.activateWindow()

    def _analysis_sources_changed(self) -> None:
        self._cancel_analysis_jobs()
        self._card_cache.clear()
        self._clear_candidate_preview()

    def _start_source_operation(self, name: str, operation: str, package_key: str | None = None) -> None:
        self._analysis_sources_changed()
        self.source_management_job_controller.start(name, operation, package_key)

    def _source_operation_succeeded(self, name: str, operation: str, result: object) -> None:
        if operation == "build_index" and isinstance(result, tuple) and len(result) == 2:
            message = f"{name}: indexed {result[0]}, skipped {result[1]}"
        elif operation == "update":
            message = f"{name}: cache updated"
        elif operation == "clear":
            message = f"{name}: cache cleared"
        else:
            message = f"{name}: line index cleared"
        self.source_settings_panel.set_operation_succeeded(name, operation, message)
        self.statusBar().showMessage(message, 5000)

    def _cancel_analysis_jobs(self) -> None:
        self.analysis_job_controller.cancel()
        self._cancel_reference_browse()
        self.residual_job_controller.cancel()
        self._cancel_gain_table()
        self._cancel_reference_jobs()

    def _analysis_project_replaced(self) -> None:
        self._dismiss_selection_menus()
        self._preview_result = None
        self._card_cache.clear()
        self._browse_sources_by_key.clear()
        self._cancel_analysis_jobs()
        self.source_management_job_controller.cancel()
        self.source_catalog = self.source_catalog.for_project(self.project)
        self.source_settings_panel.set_catalog(self.source_catalog, refresh=False)
        self.source_management_job_controller.manager = self.source_settings_panel.manager
        self._restore_composition_filter_from_project()
        self.analysis_controller = AnalysisController(self.document)
        self.accepted_components_controller = AcceptedComponentsController(self.document)
        self.analysis_job_controller.analysis_controller = self.analysis_controller
        self._gain_cache = GainEvidenceCache()
        self.residual_search_controller = ResidualSearchController(self.analysis_controller, self._gain_cache)
        self.residual_job_controller.analysis_controller = self.residual_search_controller
        self.gain_table_job_controller.analysis_controller = GainTableController(self._gain_cache, self._apply_gain_table)
        self._set_search_mode(self.document.analysis_mode, redraw=False)

    def _shutdown_analysis_jobs(self) -> None:
        if hasattr(self, "analysis_job_controller"):
            self._cancel_analysis_jobs()
            self.source_management_job_controller.cancel()
            self.analysis_job_controller.shutdown()
        if hasattr(self, "residual_job_controller"):
            self.residual_job_controller.shutdown()
        if hasattr(self, "browse_job_controller"):
            self.browse_job_controller.shutdown()
        if hasattr(self, "gain_table_job_controller"):
            self.gain_table_job_controller.shutdown()
        if hasattr(self, "source_management_job_controller"):
            self.source_management_job_controller.shutdown()
        if hasattr(self, "card_preview_jobs"):
            self.card_preview_jobs.shutdown()
            self.card_accept_jobs.shutdown()
            self.card_export_jobs.shutdown()
