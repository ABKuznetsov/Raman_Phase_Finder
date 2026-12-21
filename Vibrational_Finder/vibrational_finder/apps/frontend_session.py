"""Toolkit-neutral host for project files, Raman measurements and local references.

No live project objects cross the provider port. File jobs run in one
worker alongside reference reads and codec calls; providers poll detached views on their own
GUI event loop.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Event, Lock
from typing import TYPE_CHECKING, Literal, Protocol
from uuid import uuid4

from vibrational_finder.apps import frontend_phases
from vibrational_finder.apps.frontend_workspace import WORKSPACE_ACTIONS, apply_workspace_edit, workspace_view
from vibrational_finder.interface_model.commands import Command
from vibrational_finder.interface_model.phases import ACCEPTED, CANDIDATES, PHASE_ACTIONS
from vibrational_finder.background_commands import BackgroundCommands, BackgroundPreview, run_background_preview
from vibrational_finder.core.scientific_options import ARPLS_LOG10_LAMBDA
from vibrational_finder.core.task_runtime import run_core_task
from vibrational_finder.plugin_api.background import SpectrumView
from vibrational_finder.plugin_api.common import ArtifactRef, BandView
from vibrational_finder.plugin_api.data import (
    REFERENCE_CODEC_SLOT,
    ReferenceCandidate,
    ReferenceCodec,
    ReferenceFetchRequest,
    ReferenceFetchResult,
    ReferenceFormatInfo,
    ReferenceKey,
    ReferenceSearchRequest,
    ReferenceSearchResult,
    ReferenceSourceInfo,
)
from vibrational_finder.project_tree_commands import select_spectrum
from vibrational_finder.plugin_api.frontend import (
    ACCEPT_PHASE, REMOVE_PHASE, RUN_MATCH, RUN_GAIN,
    BACKGROUND_APPLY,
    BACKGROUND_PREVIEW,
    BACKGROUND_UNDO,
    BAND_SEARCH_RESULTS,
    CREATE_REFERENCE,
    EXPORT_REFERENCE,
    FETCH_REFERENCE,
    IMPORT_REFERENCE,
    IMPORT_SPECTRUM,
    LIST_REFERENCE_FORMATS,
    LIST_REFERENCE_SOURCES,
    OPEN_PROJECT,
    RUN_BAND_SEARCH,
    SAVE_PROJECT,
    SEARCH_REFERENCES,
    SELECT_SPECTRUM,
    UNDO_IMPORT,
    FrontendCommand,
    FrontendCommandReceipt,
    FrontendJob,
    FrontendLayer,
    FrontendTable,
    FrontendTableRow,
    FrontendView,
)
from vibrational_finder.plugin_api.ui import ActionAvailability, ActionDescriptor, PlotCurve, PlotLayerData, UIContext

if TYPE_CHECKING:
    from vibrational_finder.analysis_controller import AnalysisController, AnalysisSearchRequest
    from vibrational_finder.models import ObservedSpectrum
    from vibrational_finder.plugins import PluginRegistry, RegisteredContribution
    from vibrational_finder.plugins.package_store import PluginStore
    from vibrational_finder.project_document import ProjectDocument
    from vibrational_finder.services.local_reference_catalog import LocalReferenceCatalog

_REFERENCE_ACTIONS = (LIST_REFERENCE_SOURCES, LIST_REFERENCE_FORMATS, SEARCH_REFERENCES, FETCH_REFERENCE)
_REFERENCE_WRITES = (CREATE_REFERENCE, IMPORT_REFERENCE, EXPORT_REFERENCE)
_BACKGROUND_ACTIONS = (BACKGROUND_PREVIEW, BACKGROUND_APPLY, BACKGROUND_UNDO)
_SPECTRUM_REQUIRED = ActionAvailability(requires_project=True, requires_spectrum=True)
_NATIVE_REFERENCE_FORMATS = (
    ReferenceFormatInfo("rref", "Raman reference", ".rref", True, True),
    ReferenceFormatInfo("json", "Editable reference JSON", ".json", True, True),
)
_ACTIONS = {
    **WORKSPACE_ACTIONS,
    Command.PROJECT_NEW: ActionDescriptor(Command.PROJECT_NEW.value, "New project"),
    Command.CALIBRATE_AXIS: ActionDescriptor(Command.CALIBRATE_AXIS.value, "Axis calibration", _SPECTRUM_REQUIRED),
    Command.UNDO_PROCESSING: ActionDescriptor(Command.UNDO_PROCESSING.value, "Undo processing", _SPECTRUM_REQUIRED),
    **PHASE_ACTIONS,
    OPEN_PROJECT: ActionDescriptor(OPEN_PROJECT, "Open Raman project"),
    SAVE_PROJECT: ActionDescriptor(SAVE_PROJECT, "Save Raman project", availability=ActionAvailability(requires_project=True)),
    IMPORT_SPECTRUM: ActionDescriptor(IMPORT_SPECTRUM, "Import Raman spectrum"),
    UNDO_IMPORT: ActionDescriptor(UNDO_IMPORT, "Undo import", availability=ActionAvailability(requires_project=True)),
    RUN_BAND_SEARCH: ActionDescriptor(RUN_BAND_SEARCH, "Band search", _SPECTRUM_REQUIRED),
    BACKGROUND_PREVIEW: ActionDescriptor(
        BACKGROUND_PREVIEW, "Preview background", _SPECTRUM_REQUIRED, (ARPLS_LOG10_LAMBDA,),
        "Omit log10_lambda for Auto; supply it for manual arPLS.",
    ),
    BACKGROUND_APPLY: ActionDescriptor(BACKGROUND_APPLY, "Apply background preview", _SPECTRUM_REQUIRED),
    BACKGROUND_UNDO: ActionDescriptor(BACKGROUND_UNDO, "Undo background correction", _SPECTRUM_REQUIRED),
    LIST_REFERENCE_SOURCES: ActionDescriptor(LIST_REFERENCE_SOURCES, "List local Raman reference sources"),
    LIST_REFERENCE_FORMATS: ActionDescriptor(LIST_REFERENCE_FORMATS, "List Raman reference file formats"),
    SEARCH_REFERENCES: ActionDescriptor(SEARCH_REFERENCES, "Search local Raman references"),
    FETCH_REFERENCE: ActionDescriptor(FETCH_REFERENCE, "Open Raman reference card"),
    CREATE_REFERENCE: ActionDescriptor(CREATE_REFERENCE, "Create a User Library reference"),
    IMPORT_REFERENCE: ActionDescriptor(IMPORT_REFERENCE, "Import a reference to the User Library"),
    EXPORT_REFERENCE: ActionDescriptor(EXPORT_REFERENCE, "Export a Raman reference card"),
    SELECT_SPECTRUM: ActionDescriptor(
        SELECT_SPECTRUM, "Select spectrum",
        availability=ActionAvailability(required_artifact_kinds=("spectrum",)),
    ),
}


class StartupHandshake(Protocol):
    def mark_ready(self) -> None: ...


class _ReferenceFormatsChanged(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class _PresentedBackground:
    target: ArtifactRef
    preview: BackgroundPreview
    layers: tuple[FrontendLayer, ...]


@dataclass(frozen=True, slots=True)
class _PresentedBandSearch:
    generation: object
    revision: int
    spectrum_id: str
    table: FrontendTable


def _plugin_state_stamp(store: PluginStore) -> tuple[tuple[int, ...], ...]:
    from vibrational_finder.plugins.permissions import PermissionStore

    def stamp(path: Path) -> tuple[int, ...]:
        try:
            data = path.lstat()
        except FileNotFoundError:
            return ()
        # Both settings files are atomically replaced by the existing store.
        return data.st_dev, data.st_ino, data.st_size, data.st_mtime_ns, data.st_ctime_ns

    return stamp(store.state_path), stamp(PermissionStore(store.root).path)


class FrontendSession:
    """One host per alternate frontend run with explicit file and reference commands.

    An open cannot discard unsaved changes; Save As cannot replace an
    existing file. Imports are reversible for the life of this project.
    """

    def __init__(
        self, files: Sequence[str], handshake: StartupHandshake | None, *,
        reference_registry: PluginRegistry | None = None,
    ) -> None:
        self._handshake = handshake
        self._ready = False
        self._closed = False
        self._lock = Lock()
        self._cancel = Event()
        self._revision = 0
        self._job: FrontendJob | None = None
        self._view: FrontendView | None = None
        self._phase_view = None
        self._background_preview: _PresentedBackground | None = None
        self._band_search: _PresentedBandSearch | None = None
        self._reference_catalog: LocalReferenceCatalog | None = None
        self._reference_sources: tuple[ReferenceSourceInfo, ...] = ()
        self._reference_search: ReferenceSearchResult | None = None
        self._reference_search_source: str | None = None
        self._reference_card: ReferenceFetchResult | None = None
        self._reference_saved: ReferenceCandidate | None = None
        self._reference_registry = reference_registry
        self._reference_plugin_store: PluginStore | None = None
        self._reference_plugin_stamp: tuple[tuple[int, ...], ...] | None = None
        self._reference_formats = _NATIVE_REFERENCE_FORMATS
        self._reference_codecs: dict[str, RegisteredContribution] = {}
        warnings: list[str] = []
        self._document = run_core_task(lambda: _initial_document(files, warnings)) if files else None
        if warnings:
            self._job = FrontendJob(ArtifactRef("job", uuid4().hex), _ACTIONS[IMPORT_SPECTRUM].label,
                                    "finished", message=" · ".join(warnings))
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="raman-frontend-io")

    def __enter__(self) -> FrontendSession:
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._cancel.set()
        self._worker.shutdown(wait=True, cancel_futures=True)
        if self._document is not None:
            self._document.close_workbench()

    def mark_ready(self) -> None:
        with self._lock:
            if self._ready or self._closed:
                return
            self._ready = True
        if self._handshake is not None:
            self._handshake.mark_ready()

    def describe_interface(self):
        """The same immutable desktop description used by the native workspace."""
        from vibrational_finder.interface_model import STANDARD_INTERFACE

        with self._lock:
            return self._document.workbench.interface if self._document is not None else STANDARD_INTERFACE

    def read_view(self, after_revision: int | None = None) -> FrontendView | None:
        with self._lock:
            if after_revision is not None and after_revision >= self._revision:
                return None
            return self._snapshot()

    def submit(self, command: FrontendCommand) -> FrontendCommandReceipt:
        with self._lock:
            return self._submit(command)

    def _submit(self, command: FrontendCommand) -> FrontendCommandReceipt:
        if self._closed:
            return FrontendCommandReceipt("rejected", message="This frontend session has closed.")
        if command.view_revision != self._revision:
            return FrontendCommandReceipt("stale", message="Read the updated view and try again.")
        if command.action_id not in _ACTIONS or (command.parameters and command.action_id not in (BACKGROUND_PREVIEW, Command.CALIBRATE_AXIS, IMPORT_SPECTRUM)
                                                 and command.action_id not in WORKSPACE_ACTIONS):
            return FrontendCommandReceipt("rejected", message="Unknown action or unsupported parameters.")
        if self._busy:
            return FrontendCommandReceipt("rejected", message="Wait for the current operation.")
        if command.action_id in _REFERENCE_WRITES:
            return self._submit_reference_write(command)
        if command.reference_json is not None or command.reference_export_key is not None:
            return FrontendCommandReceipt("rejected", message="Authoring fields are only accepted for reference writes.")
        if command.action_id in PHASE_ACTIONS:
            return self._submit_phase(command)
        if command.action_id in _REFERENCE_ACTIONS:
            return self._submit_reference(command)
        if any(value is not None for value in (command.reference_source_id, command.reference_query, command.reference_fetch)):
            return FrontendCommandReceipt("rejected", message="Reference fields are only accepted for reference actions.")

        if command.action_id == Command.PROJECT_NEW:
            if command.selected_paths or command.targets or (self._document is not None and self._document.dirty):
                return FrontendCommandReceipt("rejected", message="Save the current project before creating a new one.")
            from vibrational_finder.project_document import ProjectDocument
            from vibrational_finder.project_state import VibrationalProjectState
            self._replace_document(ProjectDocument(VibrationalProjectState()))
            self._job = None
            self._advance()
            return FrontendCommandReceipt("accepted")
        if command.action_id in WORKSPACE_ACTIONS:
            if not apply_workspace_edit(self._document, command):
                return FrontendCommandReceipt("rejected", message="No change to the current project.")
            self._advance()
            return FrontendCommandReceipt("accepted")
        if command.action_id in (Command.CALIBRATE_AXIS, Command.UNDO_PROCESSING):
            return self._transform(command)
        if command.action_id == RUN_BAND_SEARCH:
            return self._submit_band_search(command)
        if command.action_id in _BACKGROUND_ACTIONS:
            return self._submit_background(command)

        if command.action_id == SELECT_SPECTRUM:
            if (
                self._document is None or command.selected_paths or len(command.targets) != 1
                or command.targets[0] not in self._snapshot().context.artifacts
            ):
                return FrontendCommandReceipt("rejected", message="Select a spectrum from the current view.")
            selection = select_spectrum(self._document, command.targets[0].id)
            if selection is None:
                return FrontendCommandReceipt("rejected", message="Select a spectrum from the current view.")
            if selection.changed:
                self._background_preview = None
                self._advance()
            return FrontendCommandReceipt("accepted")

        if command.action_id == UNDO_IMPORT:
            if command.targets or command.selected_paths or self._document is None or not self._document.undo_import():
                return FrontendCommandReceipt("rejected", message="No import can be undone for this command.")
            self._background_preview = None
            self._job = None
            self._advance()
            return FrontendCommandReceipt("accepted")

        saving = command.action_id == SAVE_PROJECT
        if command.targets or len(command.selected_paths) not in ((0, 1) if saving else (1,)):
            return FrontendCommandReceipt("rejected", message="Select exactly one file, or save to the current path.")
        path = None
        if command.selected_paths:
            selected = command.selected_paths[0]
            if not isinstance(selected, str) or not selected.strip() or "\0" in selected:
                return FrontendCommandReceipt("rejected", message="Invalid file path.")
            path = Path(selected).absolute()
        if saving and (self._document is None or (path is None and self._document.path is None)):
            return FrontendCommandReceipt("rejected", message="Open or import a project, then choose a save path.")
        is_project = path is not None and path.suffix.lower() == ".rpff"
        if command.action_id == OPEN_PROJECT:
            if not is_project:
                return FrontendCommandReceipt("rejected", message="Select a .rpff Raman project.")
            if self._document is not None and self._document.dirty:
                return FrontendCommandReceipt("rejected", message="There are unsaved changes in this project.")
        elif not saving and is_project:
            return FrontendCommandReceipt("rejected", message="Use Open Project for .rpff files.")

        metadata = {}
        if command.action_id == IMPORT_SPECTRUM and command.parameters:
            from vibrational_finder.instruments import acquisition
            try:
                metadata = acquisition(**command.parameters)
            except (TypeError, ValueError):
                return FrontendCommandReceipt("rejected", message="Invalid measurement settings.")
        return self._queue_job(command.action_id, lambda: self._run_file_operation(command.action_id, path, metadata))

    def _submit_phase(self, command: FrontendCommand) -> FrontendCommandReceipt:
        from vibrational_finder.cancellation import JobCancelled

        doc = self._document
        action = command.action_id
        spectrum = doc.active_spectrum("plot") if doc is not None else None
        query = command.reference_query
        if (spectrum is None or action not in {a.id for a in self._snapshot().actions}
                or command.selected_paths or command.reference_fetch or command.reference_source_id is not None
                or (query is not None and (action not in (RUN_MATCH, RUN_GAIN) or query.cursor or query.formula))):
            return FrontendCommandReceipt("rejected", message="Select an active spectrum and a valid phase command.")
        index = None
        if action in (ACCEPT_PHASE, REMOVE_PHASE):
            table_id = CANDIDATES.id if action == ACCEPT_PHASE else ACCEPTED.id
            table = next(t for t in self._snapshot().tables if t.id == table_id)
            index = next((i for i, row in enumerate(table.rows)
                          if row.target is not None and command.targets == (row.target,)), None)
            if index is None:
                return FrontendCommandReceipt("rejected", message="Choose a phase from the current table.")
        elif command.targets:
            return FrontendCommandReceipt("rejected", message="This operation uses the active spectrum.")

        stamp = doc._generation, doc.revision, spectrum.id

        def run():
            apply, message = frontend_phases.prepare(doc, spectrum, command, self._get_reference_catalog, index)
            with self._lock:
                if (self._closed or self._cancel.is_set() or self._document is not doc
                        or stamp != (doc._generation, doc.revision, doc.state.active_spectrum_key)
                        or not apply()):
                    raise JobCancelled()
                self._band_search = None
                self._background_preview = None
                self._job = replace(self._job, status="finished", message=message)
                self._advance()

        return self._queue_job(action, run)

    def _submit_band_search(self, command: FrontendCommand) -> FrontendCommandReceipt:
        from vibrational_finder.analysis_controller import AnalysisController
        from vibrational_finder.core.data_sources import SourceQuery

        document = self._document
        spectrum = document.active_spectrum() if document is not None else None
        if document is None or spectrum is None or command.targets or command.selected_paths:
            return FrontendCommandReceipt("rejected", message="Band search uses the active Raman spectrum.")
        filters = document.state.ui.element_states
        query = SourceQuery(
            kind=spectrum.kind,
            required_elements=frozenset(item for item, state in filters.items() if state == "required"),
            excluded_elements=frozenset(item for item, state in filters.items() if state == "excluded"),
        )
        controller = AnalysisController(document)
        try:
            sources = self._get_reference_catalog().band_search_sources()
            request = controller.make_band_search_request(spectrum.id, sources, query)
        except ValueError as exc:
            return FrontendCommandReceipt("rejected", message=str(exc))
        except OSError:
            return FrontendCommandReceipt("rejected", message="Could not read the local reference sources.")
        self._band_search = None
        return self._queue_job(RUN_BAND_SEARCH, lambda: self._run_band_search(controller, request))

    def _run_band_search(self, controller: AnalysisController, request: AnalysisSearchRequest) -> None:
        from vibrational_finder.cancellation import JobCancelled, checkpoint
        from vibrational_finder.core.spectral_metadata import excitation_wavelength_nm
        from vibrational_finder.interface_model.panels import CANDIDATES

        outcome = controller.run(request)
        rows = []
        for match in outcome.result.matches:
            checkpoint()
            card = match.candidate
            rows.append(FrontendTableRow((
                card.source, card.formula, card.name or card.entry_id,
                excitation_wavelength_nm(card), match.score.combined, None,
            )))
        table = FrontendTable(
            BAND_SEARCH_RESULTS, "Band search results",
            tuple(column.label for column in CANDIDATES.columns), tuple(rows),
        )
        with self._lock:
            if self._closed or self._job is None:
                return
            document = self._document
            if (document is not controller.document or self._cancel.is_set()
                    or document.state.active_spectrum_key != request.token.spectrum_id
                    or not controller.is_current(request)):
                raise JobCancelled()
            self._band_search = _PresentedBandSearch(
                document._generation, document.revision, request.token.spectrum_id, table,
            )
            unavailable = len(outcome.result.source_failures)
            message = f"{len(rows)} candidates"
            if unavailable:
                message += f" · {unavailable} sources unavailable"
            self._job = replace(self._job, status="finished", message=message)
            self._advance()

    def _transform(self, command):
        if (command.targets or command.selected_paths or self._document is None
                or command.action_id not in {a.id for a in self._snapshot().actions}):
            return FrontendCommandReceipt("rejected", message="Not yet available in this interface.")
        from vibrational_finder.processing_controller import SpectrumProcessingController
        from vibrational_finder.processing_state import ProcessingOperation

        controller = SpectrumProcessingController(self._document)
        key = self._document.state.active_spectrum_key
        try:
            if command.action_id == Command.CALIBRATE_AXIS:
                offset = command.parameters.get("offset")
                if (len(command.parameters) != 1 or type(offset) not in (float, int)
                        or not -10000 <= offset <= 10000 or not offset):
                    return FrontendCommandReceipt("rejected", message="Invalid axis offset.")
                controller.commit(key, ProcessingOperation("axis_offset", {"offset": offset}))
            else:
                controller.undo(key)
        except ValueError as exc:
            return FrontendCommandReceipt("rejected", message=str(exc))
        return self._processed()

    def _submit_background(self, command: FrontendCommand) -> FrontendCommandReceipt:
        document = self._document
        if document is None or self._snapshot().context.spectrum is None or command.selected_paths:
            return FrontendCommandReceipt("rejected", message="Choose an active Raman spectrum, not a file.")
        commands = BackgroundCommands(document)
        if command.action_id == BACKGROUND_PREVIEW:
            if command.targets or command.parameters.keys() - {ARPLS_LOG10_LAMBDA.id}:
                return FrontendCommandReceipt("rejected", message="Preview accepts only the optional log10_lambda.")
            try:
                power = (int(ARPLS_LOG10_LAMBDA.normalize(command.parameters[ARPLS_LOG10_LAMBDA.id]))
                         if command.parameters else None)
            except ValueError as exc:
                return FrontendCommandReceipt("rejected", message=str(exc))
            self._background_preview = None
            return self._queue_job(BACKGROUND_PREVIEW, lambda: self._run_background_preview(commands, power))

        presented = self._background_preview
        if command.action_id == BACKGROUND_APPLY:
            if presented is None or command.targets != (presented.target,):
                return FrontendCommandReceipt("rejected", message="Choose the current background preview.")
            try:
                commands.apply(presented.preview)
            except ValueError as exc:
                self._background_preview = None
                self._advance()
                return FrontendCommandReceipt("rejected", message=str(exc))
        else:
            if command.targets or not commands.can_undo():
                return FrontendCommandReceipt("rejected", message="The last processing step is not a background correction.")
            commands.undo()

        return self._processed()

    def _processed(self):
        self._background_preview = None
        self._job = None
        self._reference_sources = ()
        # Processing can invalidate accepted cards tied to the edited spectrum.
        if self._reference_search_source == "project":
            self._reference_search = None
            self._reference_search_source = None
            self._reference_card = None
        self._advance()
        return FrontendCommandReceipt("accepted")

    def _run_background_preview(self, commands: BackgroundCommands, power: int | None) -> None:
        preview = run_background_preview(commands.prepare_preview(log10_lambda=power))
        result = preview.material.background_result
        layers = tuple(
            FrontendLayer(layer_id, PlotLayerData(
                result.input.x_unit, result.input.y_unit,
                (PlotCurve(tuple(zip(result.input.x, y, strict=True)), label),),
            ))
            for layer_id, label, y in (
                ("raman.background.baseline", "Estimated background", result.estimate.baseline),
                ("raman.background.corrected", "Corrected spectrum", result.corrected),
            )
        )
        with self._lock:
            if self._closed or self._job is None:
                return
            if self._document is not commands.document or not commands.is_current(preview.request):
                raise ValueError("The spectrum or project changed. Preview the background again.")
            target = ArtifactRef("background-preview", self._job.target.id)
            self._background_preview = _PresentedBackground(target, preview, layers)
            self._job = replace(self._job, status="finished")
            self._advance()

    def _submit_reference(self, command: FrontendCommand) -> FrontendCommandReceipt:
        if command.selected_paths or command.targets:
            return FrontendCommandReceipt("rejected", message="Reference actions do not accept paths or targets.")
        source_id, query, fetch = command.reference_source_id, command.reference_query, command.reference_fetch
        if command.action_id in (LIST_REFERENCE_SOURCES, LIST_REFERENCE_FORMATS):
            if source_id is not None or query is not None or fetch is not None:
                return FrontendCommandReceipt("rejected", message="Listing sources does not accept a query or a card.")
        elif command.action_id == SEARCH_REFERENCES:
            if (
                not isinstance(source_id, str) or not source_id or not source_id.isascii()
                or not source_id.isidentifier() or len(source_id) > 64
                or not isinstance(query, ReferenceSearchRequest) or fetch is not None
            ):
                return FrontendCommandReceipt("rejected", message="Choose a local source and supply a reference query.")
        else:
            if (
                not isinstance(fetch, ReferenceFetchRequest) or not isinstance(fetch.key, ReferenceKey)
                or not isinstance(fetch.include_profile_samples, bool) or source_id is not None or query is not None
            ):
                return FrontendCommandReceipt("rejected", message="Choose a reference card from the current results.")
            search = self._reference_search
            candidate = next((item for item in search.candidates if item.key == fetch.key), None) if search else None
            if candidate is None or (fetch.expected_revision is not None and fetch.expected_revision != candidate.revision):
                return FrontendCommandReceipt("rejected", message="Choose a reference revision from the current results.")
            command = replace(command, reference_fetch=replace(fetch, expected_revision=candidate.revision))
        return self._queue_job(command.action_id, lambda: self._run_reference_operation(command))

    def _submit_reference_write(self, command: FrontendCommand) -> FrontendCommandReceipt:
        action = command.action_id
        if command.targets or any(value is not None for value in (
            command.reference_source_id, command.reference_query, command.reference_fetch,
        )):
            return FrontendCommandReceipt("rejected", message="Choose a reference authoring action without browse fields.")
        path = None
        candidate = None
        entry = None
        if action == CREATE_REFERENCE:
            if command.selected_paths or command.reference_export_key is not None or not isinstance(command.reference_json, str):
                return FrontendCommandReceipt("rejected", message="Supply one Raman reference JSON document.")
        else:
            if command.reference_json is not None or len(command.selected_paths) != 1:
                return FrontendCommandReceipt("rejected", message="Select exactly one reference file.")
            selected = command.selected_paths[0]
            if not isinstance(selected, str) or not selected.strip() or "\0" in selected:
                return FrontendCommandReceipt("rejected", message="Invalid reference file path.")
            path = Path(selected).absolute()
            if path.suffix.lower() not in {".rref", ".json"}:
                entry = self._reference_codecs.get(path.suffix.lower())
                if entry is None:
                    return FrontendCommandReceipt("rejected", message="Choose a reference file from the listed formats.")
                codec: ReferenceCodec = entry.contribution.implementation
                if (codec.encode if action == EXPORT_REFERENCE else codec.decode) is None:
                    return FrontendCommandReceipt("rejected", message="This format does not support the requested operation.")
            key = command.reference_export_key
            if action == EXPORT_REFERENCE:
                if isinstance(key, ReferenceKey):
                    candidate = next((item for item in self._export_candidates() if item.key == key), None)
                if candidate is None:
                    return FrontendCommandReceipt("rejected", message="Choose a reference from the current results or the last saved card.")
            elif key is not None:
                return FrontendCommandReceipt("rejected", message="Import creates a new card; do not specify an existing card.")
        return self._queue_job(action, lambda: self._run_reference_write(command, path, candidate, entry))

    def _export_candidates(self) -> tuple[ReferenceCandidate, ...]:
        candidates = self._reference_search.candidates if self._reference_search is not None else ()
        if self._reference_saved is not None and not any(item.key == self._reference_saved.key for item in candidates):
            return (*candidates, self._reference_saved)
        return candidates

    def _queue_job(self, action_id: str, operation: Callable[[], None]) -> FrontendCommandReceipt:
        job_id = ArtifactRef("job", uuid4().hex)
        self._job = FrontendJob(job_id, _ACTIONS[action_id].label, "queued")
        self._advance()
        self._worker.submit(self._run_job, action_id, operation)
        return FrontendCommandReceipt("accepted", job=job_id)

    @property
    def _busy(self) -> bool:
        return self._job is not None and self._job.status in {"queued", "running"}

    def _advance(self) -> None:
        self._revision += 1
        self._view = None

    def _snapshot(self) -> FrontendView:
        if self._view is not None:
            return self._view
        document = self._document
        refs: list[ArtifactRef] = []
        rows: list[FrontendTableRow] = []
        active = spectrum = None
        bands = None
        tables = []
        background = self._background_preview
        phase_layers = ()
        phase_actions = ()
        if document is not None:
            from vibrational_finder.project_model import observed_spectra

            active = document.active_spectrum("plot")
            for trace in observed_spectra(document.state):
                target = ArtifactRef("spectrum", trace.id)
                refs.append(target)
                rows.append(FrontendTableRow((trace.name, len(trace.x), trace.x_unit, trace.y_unit), target))
            if active is not None:
                try:
                    spectrum = SpectrumView(tuple(active.x), tuple(active.y), active.x_unit, active.y_unit)
                    bands = tuple(BandView(band.position, band.intensity, band.width or None)
                                  for band in document.state.sample_bands.get(active.id, ())) or None
                except ValueError:
                    # Older files may contain empty or non-finite traces.
                    # They stay selectable in the table without invalid plot data.
                    pass
            tables.append(FrontendTable("raman.spectra", "Raman spectra",
                                        ("Spectrum", "Points", "X unit", "Y unit"), tuple(rows)))
            if spectrum is not None:
                profile = document.state.profile_states.get(active.id)
                phase_actions = frontend_phases.available(profile)
                stamp = (document._generation, document.revision, active.id)
                if self._phase_view is None or self._phase_view[0] != stamp:
                    colors = document.state.candidate_colors
                    self._phase_view = (
                        stamp, tuple(frontend_phases.tables(profile, colors)) if profile else (),
                        frontend_phases.layers(profile, colors) if profile else (),
                    )
                tables.extend(self._phase_view[1])
                phase_layers = self._phase_view[2]
            else:
                self._phase_view = None
            presented = self._band_search
            if (presented is not None and presented.generation is document._generation
                    and presented.revision == document.revision
                    and presented.spectrum_id == document.state.active_spectrum_key):
                tables.append(presented.table)
        actions = []
        if not self._busy:
            if document is None or not document.dirty:
                actions.append(_ACTIONS[Command.PROJECT_NEW])
                actions.append(_ACTIONS[OPEN_PROJECT])
            actions.append(_ACTIONS[IMPORT_SPECTRUM])
            if document is not None:
                actions.append(_ACTIONS[SAVE_PROJECT])
                actions.extend(WORKSPACE_ACTIONS.values())
                if document.can_undo_import:
                    actions.append(_ACTIONS[UNDO_IMPORT])
                if spectrum is not None:
                    actions.extend(_ACTIONS[a] for a in phase_actions)
                    if frontend_phases.science_installed():
                        actions.append(_ACTIONS[Command.CALIBRATE_AXIS])
                        current = document.state.profile_states.get(active.id)
                        if current is not None and current.processing.operations:
                            actions.append(_ACTIONS[Command.UNDO_PROCESSING])
                    actions.append(_ACTIONS[BACKGROUND_PREVIEW])
                    if bands:
                        actions.append(_ACTIONS[RUN_BAND_SEARCH])
                    if background is not None:
                        actions.append(_ACTIONS[BACKGROUND_APPLY])
                    if BackgroundCommands(document).can_undo():
                        actions.append(_ACTIONS[BACKGROUND_UNDO])
            if refs:
                actions.append(_ACTIONS[SELECT_SPECTRUM])
            actions.extend(_ACTIONS[action] for action in (
                LIST_REFERENCE_SOURCES, LIST_REFERENCE_FORMATS, SEARCH_REFERENCES, CREATE_REFERENCE, IMPORT_REFERENCE,
            ))
            if self._reference_search is not None and self._reference_search.candidates:
                actions.append(_ACTIONS[FETCH_REFERENCE])
            if self._export_candidates():
                actions.append(_ACTIONS[EXPORT_REFERENCE])
        self._view = FrontendView(
            revision=self._revision,
            context=UIContext(has_project=document is not None, spectrum=spectrum, bands=bands, artifacts=tuple(refs)),
            project_title=document.state.project_name if document is not None else None,
            project_modified=document.dirty if document is not None else False,
            actions=tuple(actions),
            tables=tuple(tables),
            layers=background.layers if background is not None else phase_layers,
            jobs=(self._job,) if self._job is not None else (),
            project_has_path=document is not None and document.path is not None,
            reference_sources=self._reference_sources,
            reference_search=self._reference_search,
            reference_card=self._reference_card,
            reference_saved=self._reference_saved,
            reference_formats=self._reference_formats,
            background_preview=background.target if background is not None else None,
            active_spectrum=ArtifactRef("spectrum", active.id) if active is not None else None,
            workspace=workspace_view(document, active, spectrum) if document is not None else None,
        )
        return self._view

    def _run_job(self, action_id: str, operation: Callable[[], None]) -> None:
        from vibrational_finder.cancellation import JobCancelled, current_cancel_event

        with self._lock:
            if self._closed or self._job is None:
                return
            self._job = replace(self._job, status="running")
            self._advance()

        cancellation = current_cancel_event.set(self._cancel)
        try:
            run_core_task(operation)
        except JobCancelled:
            self._finish_job_error("cancelled", "")
        except (Exception, SystemExit) as exc:
            # Local source errors can contain private paths or archive members.
            if action_id == LIST_REFERENCE_FORMATS:
                message = "Could not read the installed reference formats."
            elif action_id == RUN_BAND_SEARCH:
                message = "Could not run Band search on local references."
            elif action_id in _REFERENCE_ACTIONS:
                message = "Could not read the local reference catalog."
            elif action_id in _REFERENCE_WRITES:
                if isinstance(exc, _ReferenceFormatsChanged):
                    message = "Reference formats changed. Refresh the format list and try again."
                elif action_id == EXPORT_REFERENCE and isinstance(exc, FileExistsError):
                    message = "A file already exists at the selected export path."
                else:
                    message = {
                        CREATE_REFERENCE: "Could not create the card. Check the Raman card fields and user library.",
                        IMPORT_REFERENCE: "Could not import the card. Check the Raman file and user library.",
                        EXPORT_REFERENCE: "Could not export this card. Refresh the selection and check the destination.",
                    }[action_id]
            else:
                message = str(exc) or type(exc).__name__
            self._finish_job_error("failed", message)
        finally:
            current_cancel_event.reset(cancellation)

    def _finish_job_error(self, status: Literal["failed", "cancelled"], message: str) -> None:
        with self._lock:
            if not self._closed and self._job is not None:
                self._job = replace(self._job, status=status, message=message)
                self._advance()

    def _run_file_operation(self, action_id: str, path: Path | None, metadata=None) -> None:
        if action_id == SAVE_PROJECT:
            self._save_selected(path)
        elif action_id == OPEN_PROJECT and path is not None:
            self._finish_open(_open_document(path))
        elif path is not None:
            warnings: list[str] = []
            trace = _load_observed(path, on_warning=warnings.append)
            self._finish_import(trace, " · ".join(warnings), metadata)

    def _get_reference_catalog(self) -> LocalReferenceCatalog:
        from vibrational_finder.services.local_reference_catalog import LocalReferenceCatalog

        catalog = self._reference_catalog
        if catalog is None:
            project = self._document.state if self._document is not None else None
            catalog = self._reference_catalog = LocalReferenceCatalog(project=project)
        return catalog

    def _run_reference_operation(self, command: FrontendCommand) -> None:
        if command.action_id == LIST_REFERENCE_FORMATS:
            self._list_reference_formats()
            return
        catalog = self._get_reference_catalog()
        sources = search = card = None
        if command.action_id == LIST_REFERENCE_SOURCES:
            sources = catalog.sources()
        elif command.reference_query is not None and command.reference_source_id is not None:
            search = catalog.search(command.reference_source_id, command.reference_query)
        elif command.reference_fetch is not None:
            card = catalog.fetch(command.reference_fetch)

        with self._lock:
            if self._closed or self._job is None:
                return
            if sources is not None:
                self._reference_sources = sources
            if search is not None:
                self._reference_search = search
                self._reference_search_source = command.reference_source_id
                self._reference_card = None
            if card is not None:
                self._reference_card = card
            self._job = replace(self._job, status="finished")
            self._advance()

    def _list_reference_formats(self) -> None:
        registry = self._reference_registry
        store = self._reference_plugin_store
        if registry is None or store is not None:
            # Native operations never start the plugin loader. This bootstrap
            # is scoped to installed reference format packages in this session.
            from vibrational_finder.core.app_paths import app_data_root
            from vibrational_finder.plugins import PluginRegistry
            from vibrational_finder.plugins.installed_loader import load_installed_plugins
            from vibrational_finder.plugins.package_store import PluginStore

            if store is None:
                store = self._reference_plugin_store = PluginStore(app_data_root() / "plugins")
            stamp = _plugin_state_stamp(store)
            if registry is None or stamp != self._reference_plugin_stamp:
                registry = PluginRegistry()
                load_installed_plugins(store, registry, only_slot=REFERENCE_CODEC_SLOT)
                self._reference_registry = registry
                # If state changes again during loading, the next listing will retry.
                self._reference_plugin_stamp = stamp
        codecs = {}
        formats = []
        for entry in registry.contributions(REFERENCE_CODEC_SLOT):
            item = entry.contribution
            codec: ReferenceCodec = item.implementation
            codecs[codec.suffix] = entry
            formats.append(ReferenceFormatInfo(
                item.id, item.label, codec.suffix, codec.decode is not None, codec.encode is not None,
            ))
        with self._lock:
            if self._closed or self._job is None:
                return
            self._reference_codecs = codecs
            self._reference_formats = (*_NATIVE_REFERENCE_FORMATS, *sorted(formats, key=lambda item: item.suffix))
            self._job = replace(self._job, status="finished")
            self._advance()

    def _run_reference_write(
        self, command: FrontendCommand, path: Path | None, candidate: ReferenceCandidate | None,
        entry: RegisteredContribution | None,
    ) -> None:
        from vibrational_finder.services.reference_card_io import (
            decode_reference_json, read_reference_card, read_reference_with_codec,
        )

        codec: ReferenceCodec | None = None
        if entry is not None:
            store = self._reference_plugin_store
            if store is not None and _plugin_state_stamp(store) != self._reference_plugin_stamp:
                raise _ReferenceFormatsChanged()
            registry = self._reference_registry
            if registry is None or all(active is not entry for active in registry.contributions(REFERENCE_CODEC_SLOT)):
                raise _ReferenceFormatsChanged()
            codec = entry.contribution.implementation

        catalog = self._get_reference_catalog()
        saved = None
        if command.reference_json is not None:
            saved = catalog.add_user_card(decode_reference_json(command.reference_json.encode("utf-8")))
        elif path is not None and command.action_id == IMPORT_REFERENCE:
            if codec is None:
                payload = read_reference_card(path)
            elif codec.decode is not None:
                payload = read_reference_with_codec(path, codec.decode)
            else:
                raise ValueError("This format does not support import.")
            saved = catalog.add_user_card(payload)
        elif path is not None and candidate is not None:
            if codec is not None and codec.encode is None:
                raise ValueError("This format does not support export.")
            catalog.export_card(candidate, path, encode=codec.encode if codec is not None else None)
        else:
            raise ValueError("Invalid reference authoring request.")

        with self._lock:
            if self._closed or self._job is None:
                return
            if saved is not None:
                self._reference_saved = saved
                self._reference_sources = ()
                # Adding a user entry invalidates user result counts and cursors.
                if self._reference_search_source == "user":
                    self._reference_search = None
                    self._reference_search_source = None
                    self._reference_card = None
            self._job = replace(self._job, status="finished")
            self._advance()

    def _replace_document(self, document: ProjectDocument) -> None:
        if self._document is not None:
            self._document.close_workbench()
        self._document = document
        self._phase_view = None
        self._background_preview = None
        self._band_search = None
        self._reference_catalog = None
        self._reference_sources = ()
        self._reference_search = None
        self._reference_search_source = None
        self._reference_card = None

    def _finish_open(self, document: ProjectDocument) -> None:
        with self._lock:
            if self._closed or self._job is None:
                return
            self._replace_document(document)
            self._job = replace(self._job, status="finished")
            self._advance()

    def _finish_import(self, trace: ObservedSpectrum, message: str = "", metadata=None) -> None:
        from vibrational_finder.project_document import ProjectDocument
        from vibrational_finder.project_state import VibrationalProjectState

        with self._lock:
            if self._closed or self._job is None:
                return
            if self._document is None:
                document = ProjectDocument(VibrationalProjectState())
            else:
                document = self._document
            document.import_observed(trace, metadata=metadata)
            self._background_preview = None
            if self._document is None:
                self._reference_catalog = None
                self._reference_sources = ()
            self._document = document
            self._job = replace(self._job, status="finished", message=message)
            self._advance()

    def _save_selected(self, path: Path | None) -> None:
        with self._lock:
            if self._closed or self._document is None:
                return
            document = self._document
        # Commands cannot change the document while a job is active. Prepare
        # and serialize outside the view lock, on the same worker.
        request = document.prepare_save(path, overwrite=path is None)
        saved = request.write()
        with self._lock:
            if self._closed or self._job is None:
                return
            if not document.complete_save(request, saved):
                raise ValueError("The project was replaced before saving finished.")
            self._job = replace(self._job, status="finished")
            self._advance()


def _initial_document(files: Sequence[str], warnings: list[str]) -> ProjectDocument | None:
    if not files:
        return None
    paths = [Path(file).absolute() for file in files]
    if any(path.suffix.lower() == ".rpff" for path in paths):
        if len(paths) != 1:
            raise ValueError("Open one .rpff project at a time; import measurements after opening it.")
        return _open_document(paths[0])

    from vibrational_finder.project_document import ProjectDocument
    from vibrational_finder.project_model import append_observed_spectrum
    from vibrational_finder.project_state import VibrationalProjectState

    state = VibrationalProjectState()
    for path in paths:
        trace = _load_observed(path, on_warning=lambda warning: warnings.append(f"{path.name}: {warning}"))
        append_observed_spectrum(state, trace)
    return ProjectDocument(state)


def _open_document(path: Path) -> ProjectDocument:
    from vibrational_finder.io.project_io import load_project
    from vibrational_finder.project_document import ProjectDocument

    return ProjectDocument(load_project(path), path=path)


def _load_observed(path: Path, *, on_warning: Callable[[str], None] | None = None) -> ObservedSpectrum:
    from vibrational_finder.io.xy_loader import load_raman_spectrum
    from vibrational_finder.models import ObservedSpectrum

    trace = load_raman_spectrum(path, on_warning=on_warning)
    if not isinstance(trace, ObservedSpectrum) or not trace.x:
        raise ValueError(f"Not a usable observed Raman spectrum: {path.name}")
    return trace
