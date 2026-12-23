"""Manual-card UI: one replaceable preview, and a queue of explicit accepts."""

from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import replace
from os.path import lexists
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QFileDialog, QMenu, QMessageBox

from vibrational_finder.apps.accepted_phases import accepted_reference, accepted_scope, prepare_accepted_export, selected_references
from vibrational_finder.interface_model.language import tr
from vibrational_finder.interface_model.reference_browsing import reference_card_text, reference_preview
from vibrational_finder.core.models import SignalKind
from vibrational_finder.models import VibrationalMatchResult
from vibrational_finder.plugin_api.data import ReferenceFetchRequest
from vibrational_finder.reference_browse_work import ReferencePreviewController, ReferencePreviewOutcome, ReferencePreviewRequest
from vibrational_finder.reference_card_work import ReferenceCardController, ReferenceCardOutcome, ReferenceCardRequest
from vibrational_finder.reference_export_work import (
    ReferenceExportController, ReferenceExportOutcome, ReferenceExportRequest, reference_file_stem,
)
from vibrational_finder.services.reference_formats import ReferenceFileFormat, list_reference_file_formats
from vibrational_finder.services.spectroscopy_source_catalog import ProjectReferenceSource
from vibrational_finder.ui.analysis_job_controller import AnalysisJobController
from vibrational_finder.ui.workspace_preferences import LAST_EXPORT_DIRECTORY_KEY


ReferenceFormatProvider = Callable[[], tuple[ReferenceFileFormat, ...]]


def add_reference_export_actions(
    menu: QMenu, export: Callable[[tuple[str, ...], str], None], keys: tuple[str, ...],
    reference_formats: ReferenceFormatProvider | None = None,
) -> None:
    def add(label: str, suffix: str) -> None:
        menu.addAction(f"Export reference as {label}…", lambda: export(keys, suffix))

    add("RREF", ".rref")
    add("JSON", ".json")
    for option in (reference_formats or list_reference_file_formats)():
        if option.entry is not None and option.info.can_export:
            suffix = option.info.suffix
            add(f"{option.info.label} ({suffix})", suffix)


class ReferenceCardActionsMixin:
    def _init_reference_card_actions(self) -> None:
        self._preview_result: VibrationalMatchResult | None = None
        self._reference_preview = None
        self._card_cache: OrderedDict[tuple[int, str], VibrationalMatchResult] = OrderedDict()
        self._pending_card_preview: ReferencePreviewRequest | None = None
        self._pending_card_accept: ReferenceCardRequest | None = None
        self._card_accept_queue: deque[ReferenceCardRequest] = deque()
        self._card_preview_timer = QTimer(self)
        self._card_preview_timer.setSingleShot(True)
        self._card_preview_timer.setInterval(85)
        self._card_preview_timer.timeout.connect(self._submit_card_preview)
        self.card_preview_jobs = AnalysisJobController(
            ReferencePreviewController(self._apply_card_preview), self, lane=self._background_lane,
        )
        self.card_accept_jobs = AnalysisJobController(
            ReferenceCardController(self._apply_card_accept), self, lane=self._background_lane,
        )
        self.card_export_jobs = AnalysisJobController(
            ReferenceExportController(self._apply_reference_export), self, lane=self._background_lane,
        )
        self.card_export_jobs.failed.connect(
            lambda message, _details: QMessageBox.warning(self, tr("Reference export"), message)
        )
        self.card_preview_jobs.failed_for_request.connect(self._card_preview_failed)
        self.card_accept_jobs.failed_for_request.connect(self._card_accept_failed)
        self.card_accept_jobs.succeeded.connect(lambda _outcome: self._start_next_card_accept())
        self.card_accept_jobs.stale.connect(lambda _outcome: self._start_next_card_accept())

    def _export_candidate_references(self, keys: tuple[str, ...], suffix: str) -> None:
        items = tuple(
            item for key in dict.fromkeys(keys)
            if (item := self.candidate_workspace.result_for_key(key, align_for_gain=False)
                or self._make_card_request(key)) is not None
        )
        self._export_references(items, suffix)

    def _export_selected_references(self, keys: tuple[str, ...], suffix: str) -> None:
        targets = tuple(map(accepted_reference, keys))
        try:
            items = selected_references(self.document, targets)
        except ValueError as exc:
            self.statusBar().showMessage(tr(str(exc)), 5000)
            return
        self._export_references(items, suffix, accepted_targets=targets)

    def _reference_file_formats(self) -> tuple[ReferenceFileFormat, ...]:
        return list_reference_file_formats()

    def _export_references(
        self, items: tuple[VibrationalMatchResult | ReferenceCardRequest, ...], suffix: str,
        *, accepted_targets=(),
    ) -> None:
        if not items:
            return
        if self.card_export_jobs.is_running():
            self.statusBar().showMessage(tr("A reference export is already running"), 4000)
            return
        directory = self.workspace_preferences.last_directory(LAST_EXPORT_DIRECTORY_KEY)
        batch = len(items) > 1
        accept_scope = accepted_scope(self.document) if accepted_targets else None
        formats = self._reference_file_formats()
        option = next((item for item in formats if item.info.suffix == suffix and item.info.can_export), None)
        if option is None:
            self.statusBar().showMessage(tr("That reference format is no longer available"), 5000)
            return
        codec_writer = option.write if option.entry is not None else None
        if suffix in {".rref", ".json"}:
            format_name = suffix[1:].upper()
            file_filter = f"{format_name} (*{suffix})"
        else:
            format_name, file_filter = option.info.label, option.file_filter
        overwrite = False
        if batch:
            name = QFileDialog.getExistingDirectory(self, f"Export {len(items)} {format_name} cards", directory)
            if not name:
                return
            target = Path(name)
        else:
            item = items[0]
            record = item.record if isinstance(item, ReferenceCardRequest) else item.candidate
            stem = reference_file_stem(record.name, record.source, record.entry_id)
            name, _ = QFileDialog.getSaveFileName(
                self, f"Export reference as {format_name}", str(Path(directory) / f"{stem}{suffix}"),
                file_filter, options=QFileDialog.Option.DontConfirmOverwrite,
            )
            if not name:
                return
            target = Path(name)
            if target.suffix.lower() != suffix:
                target = target.with_name(target.name + suffix)
            if lexists(target):
                if codec_writer is not None:
                    QMessageBox.warning(self, tr("Reference export"), tr("A file already exists. Choose a new filename."))
                    return
                if QMessageBox.question(
                    self, tr("Replace reference card?"), tr("Replace {name}?").replace("{name}", target.name),
                ) != QMessageBox.StandardButton.Yes:
                    return
                overwrite = True
        if accepted_targets:
            if accept_scope != accepted_scope(self.document):
                self.statusBar().showMessage(tr("The reference selection changed. Open the dialog again."), 5000)
                return
            try:
                request = prepare_accepted_export(self.document, accepted_targets, (str(target),),
                                                  {"suffix": suffix, "overwrite": overwrite}, formats)
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, tr("Reference export"), tr(str(exc)))
                return
        else:
            request = ReferenceExportRequest(items, target, suffix, batch, codec_writer=codec_writer, overwrite=overwrite)
        self.statusBar().showMessage(tr("Exporting {count} reference card(s)…").format(count=len(items)))
        self.card_export_jobs.start(request)

    def _apply_reference_export(self, outcome: ReferenceExportOutcome) -> bool:
        count = len(outcome.saved)
        if count:
            self.workspace_preferences.remember_directory(LAST_EXPORT_DIRECTORY_KEY, outcome.saved[0].parent)
        self.statusBar().showMessage(outcome.message, 5000)
        if outcome.warnings:
            QMessageBox.warning(self, tr("Reference export"), outcome.message + "\n\n" + "\n".join(outcome.warnings))
        return True

    def _reference_spectrum_token(self) -> tuple[str | None, int]:
        spectrum_id = self.project.active_spectrum_key
        profile = self.project.profile_states.get(spectrum_id) if spectrum_id is not None else None
        return spectrum_id, profile.processing.revision if profile is not None else 0

    def _reference_request_is_current(self, request: ReferenceCardRequest) -> bool:
        return (
            self._reference_spectrum_token() == request.spectrum_token
            and self.candidate_workspace.record_for_key(request.record.key) is request.record
            and self._reference_browse is not None and self._reference_browse.request.catalog is request.source
        )

    def _make_card_request(self, key: str) -> ReferenceCardRequest | None:
        record = self.candidate_workspace.record_for_key(key)
        outcome = self._reference_browse
        if record is None or outcome is None or key not in outcome.candidates:
            return None
        source = outcome.request.catalog
        cache_key = (id(source), key)
        cached = self._card_cache.get(cache_key)
        if cached is not None:
            self._card_cache.move_to_end(cache_key)
        return ReferenceCardRequest(record, source, self._reference_spectrum_token(), cached)

    def _remember_card(self, outcome: ReferenceCardOutcome) -> None:
        request = outcome.request
        # Project references follow edits in the document itself.
        if request.record.source == ProjectReferenceSource.name:
            return
        cache_key = (id(request.source), request.record.key)
        self._card_cache[cache_key] = outcome.preview
        self._card_cache.move_to_end(cache_key)
        while len(self._card_cache) > 16:
            self._card_cache.popitem(last=False)

    def preview_candidate(self, candidate_key: str) -> None:
        self._cancel_card_preview()
        result = self.candidate_workspace.result_for_key(candidate_key)
        if result is not None:
            self._present_card_preview(result)
            return
        outcome = self._reference_browse
        candidate = outcome.candidates.get(candidate_key) if outcome is not None else None
        if candidate is None:
            return
        self._clear_candidate_preview()
        self._pending_card_preview = ReferencePreviewRequest(
            outcome.request.catalog, ReferenceFetchRequest(candidate.key, candidate.revision),
        )
        name = candidate.name or candidate.formula
        self.candidate_workspace.status_label.setText(f"Loading reference: {name}…")
        self._card_preview_timer.start()

    def _submit_card_preview(self) -> None:
        request = self._pending_card_preview
        if request is not None and self._reference_preview_is_current(request):
            self.card_preview_jobs.start(request)
        else:
            self._pending_card_preview = None

    def _present_card_preview(self, result: VibrationalMatchResult) -> bool:
        self._reference_preview = None
        self.reference_card_details.setText(reference_card_text(None))
        spectrum = self.active_spectrum()
        if spectrum is not None and result.candidate.kind not in {SignalKind.UNKNOWN, spectrum.kind}:
            self._clear_candidate_preview()
            self.candidate_workspace.status_label.setText(tr("Select a spectrum of the same method to overlay this reference"))
            return False
        self._preview_result = result
        self._redraw_active_spectrum(preserve_view=True)
        self.candidate_workspace.status_label.setText(f"Preview: {result.candidate.name or result.candidate.entry_id}")
        return True

    def _reference_preview_is_current(self, request: ReferencePreviewRequest) -> bool:
        return self._reference_browse is not None and request.catalog is self._reference_browse.request.catalog

    def _apply_card_preview(self, outcome: ReferencePreviewOutcome) -> bool:
        if outcome.request is not self._pending_card_preview:
            return False
        self._pending_card_preview = None
        if not self._reference_preview_is_current(outcome.request):
            return False
        card = outcome.result.card
        if card is None:
            self.candidate_workspace.status_label.setText(tr("Reference unavailable"))
            return False
        self._reference_preview = reference_preview(card)
        self.reference_card_details.setText(reference_card_text(card, outcome.result.warnings))
        self._redraw_active_spectrum(preserve_view=True)
        self.candidate_workspace.status_label.setText(f"Preview: {card.name or card.formula or '—'}")
        return True

    def _card_preview_failed(self, request: ReferencePreviewRequest, message: str, _details: str) -> None:
        if request is self._pending_card_preview:
            self._pending_card_preview = None
            if self._reference_preview_is_current(request):
                self.candidate_workspace.status_label.setText(f"Reference preview unavailable: {message}")

    def _cancel_card_preview(self) -> None:
        self._card_preview_timer.stop()
        self._pending_card_preview = None
        self.card_preview_jobs.cancel()

    def _clear_candidate_preview(self) -> None:
        self._cancel_card_preview()
        if self._preview_result is not None or self._reference_preview is not None:
            self._preview_result = None
            self._reference_preview = None
            self.reference_card_details.setText(reference_card_text(None))
            self._redraw_active_spectrum(preserve_view=True)

    def _queue_card_accept(self, key: str) -> None:
        if self.active_spectrum() is None and any(
            item.candidate.key == key for item in self.project.working_references
        ):
            return
        if (self._pending_card_accept is not None and self._pending_card_accept.record.key == key
                or any(request.record.key == key for request in self._card_accept_queue)):
            return
        request = self._make_card_request(key)
        if request is not None:
            self._cancel_card_preview()
            self._card_accept_queue.append(request)
            self._start_next_card_accept()

    def _start_next_card_accept(self) -> None:
        if self._pending_card_accept is not None or self.phase_jobs.is_running():
            return
        while self._card_accept_queue:
            request = self._card_accept_queue.popleft()
            spectrum = self.active_spectrum()
            if self._reference_request_is_current(request):
                if spectrum is not None:
                    request = replace(request, spectrum=replace(spectrum, x=list(spectrum.x), y=list(spectrum.y)))
                self._pending_card_accept = request
                name = request.record.name or request.record.entry_id
                self.candidate_workspace.status_label.setText(f"Preparing reference: {name}…")
                self.card_accept_jobs.start(request)
                break

    def _apply_card_accept(self, outcome: ReferenceCardOutcome) -> bool:
        if outcome.request is not self._pending_card_accept:
            return False
        self._pending_card_accept = None
        spectrum_id, _revision = outcome.request.spectrum_token
        if not self._reference_request_is_current(outcome.request):
            return False
        self._remember_card(outcome)
        if spectrum_id is None:
            self._commit_working_reference(outcome.preview)
            name = outcome.preview.candidate.name or outcome.preview.candidate.entry_id
            self.candidate_workspace.status_label.setText(f"Selected: {name}")
            return True
        if outcome.accepted is None:
            return False
        self._commit_accepted_candidate(spectrum_id, outcome.accepted)
        candidate = outcome.accepted.candidate
        self.candidate_workspace.status_label.setText(f"Accepted: {candidate.name or candidate.entry_id}")
        return True

    def _card_accept_failed(self, request: ReferenceCardRequest, message: str, _details: str) -> None:
        if request is self._pending_card_accept:
            self._pending_card_accept = None
            if self._reference_request_is_current(request):
                self.candidate_workspace.status_label.setText(f"Cannot accept the reference: {message}")
            self._start_next_card_accept()

    def _cancel_reference_jobs(self) -> None:
        self._cancel_card_preview()
        self._pending_card_accept = None
        self._card_accept_queue.clear()
        self.card_accept_jobs.cancel()
