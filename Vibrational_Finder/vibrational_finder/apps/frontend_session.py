"""Toolkit-neutral host for project files, Raman measurements and local references.

No live project objects cross the provider port. File jobs run in one
worker alongside reference reads and codec calls; providers poll detached views on their own
GUI event loop.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, replace
from importlib.machinery import PathFinder
from pathlib import Path
from threading import Event, Lock
from typing import TYPE_CHECKING, Literal, Protocol
from uuid import uuid4

from vibrational_finder.io.project_io import PROJECT_SUFFIXES
from vibrational_finder.apps import frontend_phases, frontend_processing
from vibrational_finder.apps.accepted_phases import (
    ACCEPTED_ACTIONS, accepted_table, edit_accepted_phases, prepare_accepted_export, selected_references,
)
from vibrational_finder.apps.frontend_plugins import FrontendPlugins
from vibrational_finder.apps.frontend_workflows import WorkflowSelection, installed_workflows, recipe_methods
from vibrational_finder.interface_model.measurement import MEASUREMENT_ACTION, edit_measurement, measurement_view
from vibrational_finder.interface_model.data_sources import SOURCE_ACTIONS
from vibrational_finder.interface_model.scientific_results import (
    CAPTURE_OPERATIONS, RESULT_ACTIONS, analysis_choice, available_capture,
)
from vibrational_finder.plugin_api.frontend import (
    CANCEL_SOURCE_OPERATION, CONNECT_SOURCE, DISCONNECT_SOURCE, LIST_SOURCE_SETTINGS, MAINTAIN_SOURCE,
    SET_SOURCE_ENABLED,
    CANCEL_PLUGIN_ACTION, CLEAR_PLUGIN_LAYERS, RUN_PLUGIN_ACTION, PluginActionRoute,
    CANCEL_ANALYSIS, CANCEL_WORKFLOW, EDIT_MEASUREMENT, LIST_ANALYSES, LIST_MATCH_METHODS, LIST_WORKFLOWS, OPEN_WORKFLOW,
    RUN_ANALYSIS, RUN_WORKFLOW, SUMMARIZE_SPECTRUM,
)
from vibrational_finder.scientific_results_controller import ScientificResultsController
from vibrational_finder.interface_model.processing import CALIBRATION_SECTION, bind_spectrum, preview_parameters, processing_section
from vibrational_finder.interface_model import phase_editor
from vibrational_finder.interface_model.method_editor import available_methods, match_methods, method_parameters, panel_methods
from vibrational_finder.apps.frontend_workspace import (
    WORKSPACE_ACTIONS, apply_workspace_edit, workspace_legends, workspace_view,
)
from vibrational_finder.interface_model.workspace_actions import APPEARANCE
from vibrational_finder.plot_appearance_preferences import new_project_with_plot_defaults
from vibrational_finder.plot_legends import move_plot_legend
from vibrational_finder.interface_model.commands import Command
from vibrational_finder.band_controller import BandController
from vibrational_finder.band_plot import measured_band_options, project_measured_bands
from vibrational_finder.interface_model.phases import PHASE_ACTIONS
from vibrational_finder.background_commands import BackgroundCommands, BackgroundPreview, run_background_preview
from vibrational_finder.core.scientific_options import ARPLS_LOG10_LAMBDA
from vibrational_finder.core.task_runtime import run_core_task
from vibrational_finder.plugin_api.background import SpectrumView
from vibrational_finder.plugin_api.common import ArtifactRef, BandView
from vibrational_finder.plugin_api.plot_bands import BandPlotView
from vibrational_finder.plugin_api.data import (
    REFERENCE_CODEC_SLOT,
    ReferenceCandidate,
    ReferenceCodec,
    ReferenceEditSnapshot,
    ReferenceEditTarget,
    ReferenceFetchRequest,
    ReferenceFetchResult,
    ReferenceFormatInfo,
    ReferenceKey,
    ReferenceSearchRequest,
    ReferenceSearchResult,
    ReferenceSourceInfo,
    SourceConnection,
)
from vibrational_finder.services.project_maps import map_series
from vibrational_finder.project_tree_commands import project_tree_items, select_spectrum
from vibrational_finder.plugin_api.frontend import (
    ACCEPT_PHASE, ADD_PLOT_BAND, DELETE_PLOT_BAND, MOVE_PLOT_BAND, EXPORT_ACCEPTED_REFERENCES,
    REMOVE_PHASE, RUN_MATCH, RUN_GAIN, DECONVOLVE,
    CANCEL_PHASE_SEARCH, SET_PHASE_SEARCH_OPTIONS,
    PEAK_SHAPE, REFRESH_METHODS, SAVE_PHASE_OUTPUT, SET_PHASE_DISPLAY,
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
    MOVE_PLOT_LEGEND,
    OPEN_PROJECT,
    OPEN_REFERENCE_EDIT,
    RUN_BAND_SEARCH,
    SAVE_PROJECT,
    SEARCH_REFERENCES,
    SELECT_BAND,
    SELECT_SPECTRUM,
    UNDO_IMPORT,
    UPDATE_REFERENCE,
    FrontendCapabilities,
    FrontendCommand,
    FrontendCommandReceipt,
    FrontendJob,
    FrontendLayer,
    FrontendPatch,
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
_REFERENCE_EDITS = (OPEN_REFERENCE_EDIT, UPDATE_REFERENCE)
_BACKGROUND_ACTIONS = (BACKGROUND_PREVIEW, BACKGROUND_APPLY, BACKGROUND_UNDO)
_PARAMETER_ACTIONS = {
    BACKGROUND_PREVIEW, Command.CALIBRATE_AXIS, EDIT_MEASUREMENT, IMPORT_SPECTRUM, Command.IMPORT_FOLDER,
    OPEN_PROJECT, RUN_ANALYSIS, RUN_PLUGIN_ACTION, MAINTAIN_SOURCE, SET_SOURCE_ENABLED,
    Command.PREVIEW_PROCESSING, Command.EDIT_BAND, Command.DELETE_BAND, PEAK_SHAPE, SET_PHASE_DISPLAY,
    SET_PHASE_SEARCH_OPTIONS, MOVE_PLOT_LEGEND, ADD_PLOT_BAND, MOVE_PLOT_BAND, *WORKSPACE_ACTIONS, *ACCEPTED_ACTIONS,
}
_SPECTRUM_REQUIRED = ActionAvailability(requires_project=True, requires_spectrum=True)
_NATIVE_REFERENCE_FORMATS = (
    ReferenceFormatInfo("rref", "Raman reference", ".rref", True, True),
    ReferenceFormatInfo("json", "Editable reference JSON", ".json", True, True),
)
_ACTIONS = {
    **SOURCE_ACTIONS,
    **RESULT_ACTIONS,
    EDIT_MEASUREMENT: MEASUREMENT_ACTION,
    RUN_PLUGIN_ACTION: ActionDescriptor(RUN_PLUGIN_ACTION, "Plugin action"),
    CANCEL_PLUGIN_ACTION: ActionDescriptor(CANCEL_PLUGIN_ACTION, "Cancel plugin action"),
    CLEAR_PLUGIN_LAYERS: ActionDescriptor(CLEAR_PLUGIN_LAYERS, "Clear plugin overlays"),
    "raman.plugins.refresh-ui": ActionDescriptor("raman.plugins.refresh-ui", "Loading plugin panels…"),
    Command.PLUGIN_MATCH: ActionDescriptor(Command.PLUGIN_MATCH.value, "Plugin Match…", _SPECTRUM_REQUIRED),
    LIST_MATCH_METHODS: ActionDescriptor(LIST_MATCH_METHODS, "List Match scorers", _SPECTRUM_REQUIRED),
    **frontend_processing.ACTIONS,
    **frontend_processing.PLOT_BAND_ACTIONS,
    **WORKSPACE_ACTIONS,
    MOVE_PLOT_LEGEND: ActionDescriptor(MOVE_PLOT_LEGEND, "Move plot legend", ActionAvailability(requires_project=True)),
    **ACCEPTED_ACTIONS,
    Command.PROJECT_NEW: ActionDescriptor(Command.PROJECT_NEW.value, "New project"),
    Command.CALIBRATE_AXIS: ActionDescriptor(Command.CALIBRATE_AXIS.value, "Axis calibration", _SPECTRUM_REQUIRED),
    Command.UNDO_PROJECT: ActionDescriptor(Command.UNDO_PROJECT.value, "Undo project edit"),
    Command.REDO_PROJECT: ActionDescriptor(Command.REDO_PROJECT.value, "Redo project edit"),
    Command.UNDO_PROCESSING: ActionDescriptor(Command.UNDO_PROCESSING.value, "Undo processing", _SPECTRUM_REQUIRED),
    Command.REDO_PROCESSING: ActionDescriptor(Command.REDO_PROCESSING.value, "Redo processing", _SPECTRUM_REQUIRED),
    **PHASE_ACTIONS,
    OPEN_PROJECT: ActionDescriptor(OPEN_PROJECT, "Open Raman project"),
    SAVE_PROJECT: ActionDescriptor(SAVE_PROJECT, "Save Raman project", availability=ActionAvailability(requires_project=True)),
    IMPORT_SPECTRUM: ActionDescriptor(IMPORT_SPECTRUM, "Import Raman spectrum"),
    Command.IMPORT_FOLDER: ActionDescriptor(Command.IMPORT_FOLDER.value, "Import folder…"),
    Command.CANCEL_IMPORT: ActionDescriptor(Command.CANCEL_IMPORT.value, "Cancel import"),
    UNDO_IMPORT: ActionDescriptor(UNDO_IMPORT, "Undo import", availability=ActionAvailability(requires_project=True)),
    RUN_BAND_SEARCH: ActionDescriptor(RUN_BAND_SEARCH, "Band search", _SPECTRUM_REQUIRED),
    SELECT_BAND: ActionDescriptor(SELECT_BAND, "Select a band", ActionAvailability(requires_project=True)),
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
    OPEN_REFERENCE_EDIT: ActionDescriptor(OPEN_REFERENCE_EDIT, "Edit reference"),
    UPDATE_REFERENCE: ActionDescriptor(UPDATE_REFERENCE, "Save reference"),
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

    permissions = PermissionStore(store.root)
    return stamp(store.state_path), stamp(permissions.path), stamp(permissions.contribution_path)


class FrontendSession:
    """One host per alternate frontend run with explicit file and reference commands.

    An open cannot discard unsaved changes; Save As cannot replace an
    existing file. Imports are reversible for the life of this project.
    """

    def __init__(
        self, files: Sequence[str], handshake: StartupHandshake | None, *,
        reference_registry: PluginRegistry | None = None, presentation_registry: PluginRegistry | None = None,
    ) -> None:
        self._handshake = handshake
        self._ready = False
        self._closed = False
        self._lock = Lock()
        self._cancel = Event()
        self._revision = 0
        self._job: FrontendJob | None = None
        self._job_action: str | None = None
        self._phase_controller = None
        self._result_selection: ArtifactRef | None = None
        self._workflows: tuple[WorkflowSelection, ...] = ()
        self._recipe: WorkflowSelection | None = None
        self._workflow_outputs = ()
        self._analyses = ()
        self._match_methods = ()
        self._view: FrontendView | None = None
        self._previous_view: FrontendView | None = None
        self._phase_view = None
        self._processing = None
        self._panel_cache = None
        self._processing_releases = None
        self._shape_registry = None
        self._background_preview: _PresentedBackground | None = None
        self._band_search: _PresentedBandSearch | None = None
        self._reference_catalog: LocalReferenceCatalog | None = None
        self._reference_sources: tuple[ReferenceSourceInfo, ...] = ()
        self._source_settings = None
        self._source_rows = ()
        self._source_selection = None
        self._reference_search: ReferenceSearchResult | None = None
        self._reference_search_source: str | None = None
        self._reference_card: ReferenceFetchResult | None = None
        self._reference_saved: ReferenceCandidate | None = None
        self._reference_edit: ReferenceEditSnapshot | None = None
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
        from vibrational_finder.core.app_paths import app_data_root
        from vibrational_finder.plugins.package_store import PluginStore

        self._plugins = FrontendPlugins(PluginStore(app_data_root() / "plugins"), presentation_registry)
        self._fixed_plugin_registry = presentation_registry is not None
        self._plugin_stamp = ((), (), ())
        self._plugin_route = None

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

    def action_catalog(self):
        """Expose metadata only. Invocations still pass through submit and binding checks."""
        with self._lock:
            if self._closed or self._document is None:
                return {}
            return self._document.workbench.action_catalog()

    def describe_interface(self, capabilities=FrontendCapabilities()):
        """The same immutable desktop description used by the native workspace."""
        from vibrational_finder.interface_model import STANDARD_INTERFACE

        with self._lock:
            spec = self._document.workbench.interface if self._document is not None else STANDARD_INTERFACE
            return spec.for_frontend(capabilities)

    def open_map_demo(self, revision):
        from vibrational_finder.apps.learning_demo import map_demo
        from vibrational_finder.project_document import ProjectDocument
        with self._lock:
            if self._closed or self._busy or revision != self._revision:
                raise ValueError("Wait for the current project operation to finish.")
            if self._document is not None and self._document.dirty:
                raise ValueError("There are unsaved changes in this project.")
            self._replace_document(ProjectDocument(map_demo()))
            self._job = None
            self._advance()

    def begin_map_workspace(self, revision, *, embedded=False):
        """Built-in Tk renderer gets a detached editor with a checked commit callback."""
        from vibrational_finder.apps.map_workspace import document_maps
        from vibrational_finder.project_document import ProjectDocument

        def verify(*, commit=False):
            stale = self._document is not original if embedded and commit else revision != self._revision
            if self._closed or self._busy or stale:
                raise ValueError("The project changed. Reopen Raman maps.")

        @contextmanager
        def publish(added):
            with self._lock:
                verify(commit=True)
                yield
                if self._document is None:
                    if not document.state.maps:
                        return
                    self._replace_document(document)
                if added:
                    self._background_preview = self._phase_view = self._band_search = None
                self._job = None
                self._advance()

        with self._lock:
            verify()
            original = self._document
            document = original or ProjectDocument(new_project_with_plot_defaults())
            return document_maps(document, publish=publish, embedded=embedded)

    def recovery_status(self, *, retry=False):
        with self._lock:
            if self._closed or self._document is None:
                return "durable"
            return self._document.recovery_status(retry=retry)

    def _sync_document(self):
        doc = self._document
        if not self._closed and doc is not None and doc.workbench.changed() and self._view is not None:
            self._advance()

    def read_view(self, after_revision: int | None = None) -> FrontendView | None:
        with self._lock:
            self._sync_document()
            self._refresh_plugin_ui()
            if after_revision is not None and after_revision >= self._revision:
                return None
            return self._snapshot()

    def read_patch(self, after_revision: int | None = None) -> FrontendPatch | None:
        with self._lock:
            self._sync_document()
            self._refresh_plugin_ui()
            if after_revision == self._revision:
                return None
            previous = self._previous_view
            if previous is None or previous.revision != after_revision:
                previous = None
            return FrontendPatch.between(previous, self._snapshot())

    def submit(self, command: FrontendCommand) -> FrontendCommandReceipt:
        with self._lock:
            self._sync_document()
            return self._submit(command)

    def _submit(self, command: FrontendCommand) -> FrontendCommandReceipt:
        if self._closed:
            return FrontendCommandReceipt("rejected", message="This frontend session has closed.")
        if command.view_revision != self._revision:
            return FrontendCommandReceipt("stale", message="Read the updated view and try again.")
        if command.processing_method is not None and command.action_id != Command.PREVIEW_PROCESSING:
            return FrontendCommandReceipt("rejected", message="Select a processing preview.")
        if command.analysis_method is not None and command.action_id not in (RUN_ANALYSIS, Command.PLUGIN_MATCH):
            return FrontendCommandReceipt("rejected", message="Select a scientific analysis action.")
        if command.workflow_methods and command.action_id != RUN_WORKFLOW:
            return FrontendCommandReceipt("rejected", message="Choose a workflow before overriding a method.")
        if command.plugin_action is not None and command.action_id != RUN_PLUGIN_ACTION:
            return FrontendCommandReceipt("rejected", message="Choose a displayed plugin action.")
        if command.source_connection is not None and command.action_id != CONNECT_SOURCE:
            return FrontendCommandReceipt("rejected", message="Choose a source connection action.")
        if command.action_id == "raman.plugins.refresh-ui":
            return FrontendCommandReceipt("rejected", message="Plugin panels are refreshed from installed declarations.")
        if command.action_id not in _ACTIONS or (command.parameters and command.action_id not in _PARAMETER_ACTIONS):
            return FrontendCommandReceipt("rejected", message="Unknown action or unsupported parameters.")
        if command.action_id in (
            CANCEL_WORKFLOW, CANCEL_ANALYSIS, Command.CANCEL_IMPORT, CANCEL_PLUGIN_ACTION, CANCEL_SOURCE_OPERATION,
            CANCEL_PHASE_SEARCH,
        ):
            expected = {CANCEL_WORKFLOW: (RUN_WORKFLOW,), CANCEL_ANALYSIS: (RUN_ANALYSIS, Command.PLUGIN_MATCH),
                        CANCEL_PLUGIN_ACTION: (RUN_PLUGIN_ACTION,),
                        CANCEL_PHASE_SEARCH: (RUN_MATCH, RUN_GAIN, ACCEPT_PHASE, REMOVE_PHASE),
                        CANCEL_SOURCE_OPERATION: (MAINTAIN_SOURCE,),
                        Command.CANCEL_IMPORT: (IMPORT_SPECTRUM, Command.IMPORT_FOLDER)}[command.action_id]
            if (self._busy and self._job_action in expected and command.targets == (self._job.target,)
                    and not command.selected_paths):
                self._cancel.set()
                self._advance()
                return FrontendCommandReceipt("accepted")
            return FrontendCommandReceipt("rejected", message="No current calculation to cancel.")
        if self._busy:
            return FrontendCommandReceipt("rejected", message="Wait for the current operation.")
        if command.action_id in _REFERENCE_EDITS:
            return self._submit_reference_edit(command)
        if command.reference_edit_target is not None:
            return FrontendCommandReceipt("rejected", message="Choose a reference editing action.")
        if command.action_id in _REFERENCE_WRITES:
            return self._submit_reference_write(command)
        if command.reference_json is not None or command.reference_export_key is not None:
            return FrontendCommandReceipt("rejected", message="Authoring fields are only accepted for reference writes.")
        if command.action_id in SOURCE_ACTIONS:
            return self._submit_source_settings(command)
        if command.action_id in PHASE_ACTIONS:
            return self._submit_phase(command)
        if command.action_id in _REFERENCE_ACTIONS:
            return self._submit_reference(command)
        if command.action_id in (LIST_MATCH_METHODS, Command.PLUGIN_MATCH):
            return self._submit_plugin_match(command)
        if any(value is not None for value in (command.reference_source_id, command.reference_query, command.reference_fetch)):
            return FrontendCommandReceipt("rejected", message="Reference fields are only accepted for reference actions.")

        if command.action_id in ACCEPTED_ACTIONS:
            return self._submit_accepted_references(command)
        if command.action_id in (RUN_PLUGIN_ACTION, CLEAR_PLUGIN_LAYERS):
            return self._submit_plugin_ui(command)
        if command.action_id == EDIT_MEASUREMENT:
            view = self._snapshot()
            if not view.measurement or command.selected_paths or command.targets != (view.measurement.target,):
                return FrontendCommandReceipt("rejected", message="Select the current measurement.")
            try:
                edit_measurement(self._document, view.measurement.target.id, command.parameters)
            except ValueError as exc:
                return FrontendCommandReceipt("rejected", message=str(exc))
            self._advance()
            return FrontendCommandReceipt("accepted")
        if command.action_id in RESULT_ACTIONS:
            return self._submit_results(command)

        if command.action_id == Command.PROJECT_NEW:
            if command.selected_paths or command.targets or (self._document is not None and self._document.dirty):
                return FrontendCommandReceipt("rejected", message="Save the current project before creating a new one.")
            from vibrational_finder.project_document import ProjectDocument
            self._replace_document(ProjectDocument(new_project_with_plot_defaults()))
            self._job = None
            self._advance()
            return FrontendCommandReceipt("accepted")
        if command.action_id == APPEARANCE and self._document is None:
            from vibrational_finder.project_document import ProjectDocument

            document = ProjectDocument(new_project_with_plot_defaults())
            if not apply_workspace_edit(document, command):
                return FrontendCommandReceipt("rejected", message="No change to the current project.")
            self._replace_document(document)
            self._advance()
            return FrontendCommandReceipt("accepted")
        if command.action_id == MOVE_PLOT_LEGEND:
            view = self._snapshot()
            if (self._document is None or command.selected_paths or command.parameters.keys() != {"x", "y"}
                    or not any(command.targets == (legend.target,) for legend in view.legends)):
                return FrontendCommandReceipt("rejected", message="Choose a current legend and a position on the plot.")
            if not move_plot_legend(self._document, command.targets[0], command.parameters["x"], command.parameters["y"]):
                return FrontendCommandReceipt("rejected", message="No change to the current project.")
            self._advance()
            return FrontendCommandReceipt("accepted")
        if command.action_id in WORKSPACE_ACTIONS:
            if not apply_workspace_edit(self._document, command):
                return FrontendCommandReceipt("rejected", message="No change to the current project.")
            if command.action_id == Command.DELETE_ITEM:
                return self._processed()
            self._advance()
            return FrontendCommandReceipt("accepted")
        if command.action_id in (Command.CALIBRATE_AXIS, Command.UNDO_PROCESSING, Command.REDO_PROCESSING, Command.RESET_PROCESSING):
            return self._transform(command)
        if command.action_id in frontend_processing.ACTIONS:
            return self._submit_processing(command)
        if command.action_id == RUN_BAND_SEARCH:
            return self._submit_band_search(command)
        if command.action_id in _BACKGROUND_ACTIONS:
            return self._submit_background(command)

        if command.action_id == SELECT_BAND:
            return self._select_band(command)
        if command.action_id in frontend_processing.PLOT_BAND_ACTIONS:
            if self._document is None:
                return FrontendCommandReceipt("rejected", message="Choose a target on the current spectrum plot.")
            try:
                selection = BandController(self._document).edit_plot(self._snapshot().band_plot, command)
            except (OSError, ValueError) as exc:
                return FrontendCommandReceipt("rejected", message=str(exc))
            if selection.changed:
                self._background_preview = None
                self._plugins.display = None
            self._advance()
            return FrontendCommandReceipt("accepted")
        if command.action_id == SELECT_SPECTRUM:
            if (
                self._document is None or command.selected_paths or len(command.targets) != 1
                or command.targets[0] not in self._snapshot().context.artifacts
            ):
                return FrontendCommandReceipt("rejected", message="Select a spectrum from the current view.")
            try:
                selection = select_spectrum(self._document, command.targets[0].id)
            except (OSError, ValueError) as exc:
                return FrontendCommandReceipt("rejected", message=str(exc))
            if selection is None:
                return FrontendCommandReceipt("rejected", message="Select a spectrum from the current view.")
            if selection.changed:
                self._background_preview = None
                self._plugins.display = None
                self._advance()
            return FrontendCommandReceipt("accepted")

        if command.action_id in (Command.UNDO_PROJECT, Command.REDO_PROJECT):
            if command.targets or command.selected_paths or self._document is None or command.parameters:
                return FrontendCommandReceipt("rejected", message="Choose an open project.")
            try:
                self._document.navigate("undo" if command.action_id == Command.UNDO_PROJECT else "redo")
            except (OSError, ValueError) as exc:
                return FrontendCommandReceipt("rejected", message=str(exc))
            self._phase_controller = self._phase_view = self._result_selection = None
            self._workflow_outputs = ()
            return self._processed()

        if command.action_id == UNDO_IMPORT:
            if command.targets or command.selected_paths or self._document is None or not self._document.undo_import():
                return FrontendCommandReceipt("rejected", message="No import can be undone for this command.")
            self._background_preview = None
            self._job = None
            self._advance()
            return FrontendCommandReceipt("accepted")

        folder = command.action_id == Command.IMPORT_FOLDER
        multi_file = command.action_id == IMPORT_SPECTRUM and len(command.selected_paths) > 1
        if folder or multi_file:
            if (command.targets or (folder and len(command.selected_paths) != 1)
                    or any(not isinstance(path, str) or not path.strip() or "\0" in path for path in command.selected_paths)):
                return FrontendCommandReceipt("rejected", message="Select a folder or Raman spectrum files.")
            from vibrational_finder.instruments import acquisition

            paths = tuple(Path(path).absolute() for path in command.selected_paths)
            try:
                metadata = acquisition(**command.parameters)
            except (TypeError, ValueError):
                return FrontendCommandReceipt("rejected", message="Invalid measurement settings.")
            return self._queue_job(command.action_id, lambda: self._run_batch_import(paths, metadata, folder=folder))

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
        is_project = path is not None and path.suffix.lower() in PROJECT_SUFFIXES
        if command.action_id == OPEN_PROJECT:
            if not is_project:
                return FrontendCommandReceipt("rejected", message="Select a .rpff or .scp Raman project.")
            if command.parameters:
                number = command.parameters.get("revision")
                if len(command.parameters) != 1 or type(number) is not int or not 1 <= number <= 2**63 - 1:
                    return FrontendCommandReceipt("rejected", message="Invalid project version.")
            if self._document is not None and self._document.dirty:
                return FrontendCommandReceipt("rejected", message="There are unsaved changes in this project.")
        elif not saving and is_project:
            return FrontendCommandReceipt("rejected", message="Use Open Project for .rpff or .scp files.")

        metadata = {}
        if command.action_id == OPEN_PROJECT:
            return self._queue_job(OPEN_PROJECT, lambda: self._finish_open(
                _open_document(path, revision=command.parameters.get("revision"))))
        if command.action_id == IMPORT_SPECTRUM and command.parameters:
            from vibrational_finder.instruments import acquisition
            try:
                metadata = acquisition(**command.parameters)
            except (TypeError, ValueError):
                return FrontendCommandReceipt("rejected", message="Invalid measurement settings.")
        return self._queue_job(command.action_id, lambda: self._run_file_operation(command.action_id, path, metadata))

    def _submit_phase(self, command: FrontendCommand) -> FrontendCommandReceipt:
        from vibrational_finder.cancellation import JobCancelled
        from vibrational_finder.interface_model.phase_search import store_options

        doc = self._document
        action = command.action_id
        spectrum = doc.active_spectrum("plot") if doc is not None else None
        query = command.reference_query
        if doc is not None and doc.state.active_spectrum_key is None and action == REMOVE_PHASE and not (
            command.selected_paths or command.parameters or query or command.reference_fetch or command.reference_source_id
        ):
            from vibrational_finder.accepted_components_controller import AcceptedComponentsController

            try:
                item, = selected_references(doc, command.targets)
            except ValueError as exc:
                return FrontendCommandReceipt("rejected", message=str(exc))
            AcceptedComponentsController(doc).remove(None, item.candidate.key)
            return self._processed()
        fetch = command.reference_fetch
        if fetch is not None:
            page = self._reference_search
            if (action != ACCEPT_PHASE or command.targets or not isinstance(fetch, ReferenceFetchRequest)
                    or not page or not any(c.key == fetch.key and c.revision == fetch.expected_revision
                                           for c in page.candidates)):
                return FrontendCommandReceipt("rejected", message="Choose a reference revision from the current results.")
        if (spectrum is None or action not in {a.id for a in self._snapshot().actions}
                or command.selected_paths or command.reference_source_id is not None
                or (query is not None and (action not in (RUN_MATCH, RUN_GAIN) or query.cursor or query.formula))):
            return FrontendCommandReceipt("rejected", message="Select an active spectrum and a valid phase command.")
        if action not in (ACCEPT_PHASE, REMOVE_PHASE) and command.targets:
            return FrontendCommandReceipt("rejected", message="This operation uses the active spectrum.")

        if action == SET_PHASE_SEARCH_OPTIONS:
            try:
                store_options(doc, command.parameters)
            except (TypeError, ValueError) as exc:
                return FrontendCommandReceipt("rejected", message=str(exc))
            self._job = None
            self._advance()
            return FrontendCommandReceipt("accepted")

        editor = self._snapshot().phase_editor
        if action == SET_PHASE_DISPLAY:
            if not phase_editor.set_display(doc, editor, command.parameters):
                return FrontendCommandReceipt("rejected", message="Invalid phase display setting.")
            self._job = None
            self._advance()
            return FrontendCommandReceipt("accepted")
        if action == PEAK_SHAPE:
            p = command.parameters
            if p.keys() != {"id", "version"} or not any(
                m.available and (m.id, m.version) == (p["id"], p["version"]) for m in editor.models
            ):
                return FrontendCommandReceipt("rejected", message="Peak shape unavailable.")
        if action == SAVE_PHASE_OUTPUT:
            profile = doc.state.profile_states[spectrum.id]
            saved = profile.phase_fit
            records = phase_editor.phase_records(profile, doc.state.candidate_colors, saved.references)
            try:
                trace = phase_editor.save_output(doc, spectrum.id, saved.fit, records)
            except ValueError as exc:
                return FrontendCommandReceipt("rejected", message=str(exc))
            doc.focus_spectrum(trace.id)
            return self._processed()

        stamp = doc._generation, doc.revision, spectrum.id
        phase_request = None
        if action != REFRESH_METHODS:
            try:
                phase_request = frontend_phases.PhaseRequest.capture(doc, spectrum, command, self._get_reference_catalog)
            except ValueError as exc:
                return FrontendCommandReceipt("rejected", message=str(exc))

        def run():
            registry = None
            if action in (REFRESH_METHODS, DECONVOLVE, PEAK_SHAPE):
                from vibrational_finder.plugins import get_registry
                registry = get_registry()
            if phase_request is not None:
                if self._phase_controller is None:
                    self._phase_controller = frontend_phases.PhaseAnalysisController()
                outcome = self._phase_controller.run(phase_request)
            with self._lock:
                if (self._closed or self._cancel.is_set() or self._document is not doc
                        or stamp != (doc._generation, doc.revision, doc.state.active_spectrum_key)
                        or (phase_request is not None and not self._phase_controller.apply_if_current(outcome))):
                    raise JobCancelled()
                if registry is not None:
                    self._shape_registry = registry
                    self._phase_view = None
                if action == REFRESH_METHODS:
                    self._panel_cache = self._processing = None
                    self._job = replace(self._job, status="finished")
                    self._advance()
                    return
                self._band_search = None
                self._background_preview = None
                self._job = replace(self._job, status="finished", message=outcome.message)
                self._advance()

        return self._queue_job(action, run)

    def _select_band(self, command):
        doc, view = self._document, self._snapshot()
        if doc is None or command.selected_paths or len(command.targets) != 1:
            return FrontendCommandReceipt("rejected", message="Select a current measured band.")
        target = command.targets[0]
        available = (not view.band_plot.preview and any(marker.target == target for marker in view.band_plot.markers)) or any(
            row.target == target for table in view.tables if table.id == frontend_processing.BAND_TABLE for row in table.rows
        )
        if not available:
            return FrontendCommandReceipt("rejected", message="Select a current measured band.")
        try:
            resolved = BandController(doc).select(target)
        except (OSError, ValueError) as exc:
            return FrontendCommandReceipt("rejected", message=str(exc))
        if resolved is None:
            return FrontendCommandReceipt("rejected", message="Select a current measured band.")
        selection, _, _ = resolved
        if selection.changed:
            self._background_preview = None
            self._plugins.display = None
        self._advance()
        return FrontendCommandReceipt("accepted")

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
        from vibrational_finder.cancellation import checkpoint
        from vibrational_finder.core.spectral_metadata import excitation_wavelength_nm
        from vibrational_finder.interface_model.panels import CANDIDATES

        outcome = controller.run(request)
        rows = []
        from .frontend_phases import match_evidence
        for match in outcome.result.matches:
            checkpoint()
            card = match.candidate
            rows.append(FrontendTableRow((
                card.source, card.formula, card.name or card.entry_id,
                excitation_wavelength_nm(card), match.score.combined, None,
            ), markers=tuple(b.position for b in match.reference_bands), evidence=match_evidence(match)))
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

    def _submit_processing(self, command):
        view = self._snapshot()
        doc = self._document
        action = command.action_id
        if doc is None or command.selected_paths or action not in {a.id for a in view.actions}:
            return FrontendCommandReceipt("rejected", message="Choose an active Raman spectrum.")
        try:
            if action in (Command.APPLY_PROCESSING, Command.CANCEL_PROCESSING):
                pending = self._processing
                if (pending is None or command.targets != (pending.view.target,)
                        or pending.state != frontend_processing.stamp(doc)):
                    return FrontendCommandReceipt("rejected", message="Preview again before applying.")
                if action == Command.APPLY_PROCESSING:
                    try:
                        applied = pending.commit()
                    except (OSError, ValueError, TypeError, RecursionError) as exc:
                        if pending.band_detection is not None:
                            self._processing = self._job = None
                            self._advance()
                        return FrontendCommandReceipt("rejected", message=str(exc))
                    completed = (FrontendJob(ArtifactRef("job", uuid4().hex), "Apply detected", "finished", message=applied)
                                 if pending.band_detection is not None else None)
                    return self._processed(completed=completed)
                if pending.reject is not None:
                    pending.reject()
                self._processing = self._job = None
                self._advance()
                return FrontendCommandReceipt("accepted")
            if command.targets:
                return FrontendCommandReceipt("rejected", message="This operation uses the active spectrum.")
            if action in frontend_processing.BAND_ACTIONS:
                frontend_processing.edit_band(doc, command)
                return self._processed()
            values = dict(command.parameters)
            provider = command.processing_method
            if provider is not None:
                section = next((p for p in view.processing_panels if any(m.method == provider for m in p.methods)), None)
                if section is None:
                    raise ValueError("This processing method is unavailable.")
                if not section.preview_available:
                    raise ValueError("Enable SciPy in Settings to process spectra.")
                params = method_parameters(section, provider, values)
            else:
                key = values.pop("section", None)
                section = next((p for p in view.processing_panels if p.key == key and p.action == action), None)
                if section is None:
                    raise ValueError("Unknown processing panel.")
                if not section.preview_available:
                    raise ValueError("Enable SciPy in Settings to process spectra.")
                params = preview_parameters(section, values)
        except (OSError, ValueError, IndexError, TypeError) as exc:
            return FrontendCommandReceipt("rejected", message=str(exc))
        self._background_preview = self._processing = None
        state = frontend_processing.stamp(doc)
        target = ArtifactRef("processing-preview", uuid4().hex)

        def run():
            proposal = frontend_processing.prepare(doc, section, params, target, provider=provider,
                                                   releases=self._processing_releases)
            with self._lock:
                if self._closed or self._cancel.is_set():
                    return
                if self._document is not doc or state != frontend_processing.stamp(doc) or proposal.state != state:
                    raise ValueError("The spectrum or project changed. Preview again.")
                if proposal.band_detection is not None:
                    proposal.band_detection.validate(doc)
                self._processing = proposal
                self._job = replace(self._job, status="finished", message=proposal.view.message)
                self._advance()

        return self._queue_job(action, run)

    def _transform(self, command):
        if (command.targets or command.selected_paths or self._document is None
                or command.action_id not in {a.id for a in self._snapshot().actions}):
            return FrontendCommandReceipt("rejected", message="Not yet available in this interface.")
        from vibrational_finder.processing_controller import SpectrumProcessingController

        controller = SpectrumProcessingController(self._document)
        key = self._document.state.active_spectrum_key
        try:
            if command.action_id == Command.CALIBRATE_AXIS:
                # Keep the existing one-call action for clients that do not show an editor.
                section = processing_section(CALIBRATION_SECTION)
                params = preview_parameters(section, command.parameters)
                frontend_processing.prepare(self._document, section, params,
                                            ArtifactRef("processing-preview", uuid4().hex)).commit()
            elif command.action_id == Command.REDO_PROCESSING:
                controller.redo(key)
            elif command.action_id == Command.RESET_PROCESSING:
                controller.reset(key)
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
            self._background_preview = self._processing = None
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

    def _processed(self, *, completed=None):
        from vibrational_finder.interface_model.reference_browsing import ENABLED_REFERENCE_SOURCES

        self._background_preview = self._processing = self._band_search = None
        self._job = completed
        self._reference_sources = ()
        # Processing can invalidate accepted cards tied to the edited spectrum.
        if self._reference_search_source in ("project", ENABLED_REFERENCE_SOURCES):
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

    def _submit_accepted_references(self, command: FrontendCommand) -> FrontendCommandReceipt:
        doc, action = self._document, command.action_id
        if doc is None or action not in {item.id for item in self._snapshot().actions}:
            return FrontendCommandReceipt("rejected", message="Choose references from the current accepted list.")
        if action != EXPORT_ACCEPTED_REFERENCES:
            if command.selected_paths:
                return FrontendCommandReceipt("rejected", message="Invalid accepted reference edit.")
            try:
                changed = edit_accepted_phases(doc, action, command.targets, command.parameters)
            except ValueError as exc:
                return FrontendCommandReceipt("rejected", message=str(exc))
            if not changed:
                return FrontendCommandReceipt("rejected", message="No change to the current project.")
            self._job = None
            self._advance()
            return FrontendCommandReceipt("accepted")

        from vibrational_finder.plugins import PluginRegistry
        from vibrational_finder.reference_export_work import ReferenceExportController
        from vibrational_finder.services.reference_formats import list_reference_file_formats

        suffix = command.parameters.get("suffix")
        entry = self._reference_codecs.get(suffix) if isinstance(suffix, str) else None
        try:
            # A codec selected by a detached client must still match its last listing.
            store = self._reference_plugin_store
            registry = self._reference_registry if entry is not None else PluginRegistry()
            if entry is not None and (registry is None or (
                    store is not None and _plugin_state_stamp(store) != self._reference_plugin_stamp)):
                raise _ReferenceFormatsChanged()
            formats = list_reference_file_formats(registry=registry, store=store)
            formats = tuple(option for option in formats if option.entry is entry)
            if entry is not None and not formats:
                raise _ReferenceFormatsChanged()
            request = prepare_accepted_export(doc, command.targets, command.selected_paths, command.parameters, formats)
        except _ReferenceFormatsChanged:
            return FrontendCommandReceipt("rejected", message="Reference formats changed. Refresh the format list and try again.")
        except (OSError, ValueError) as exc:
            return FrontendCommandReceipt("rejected", message=str(exc))

        def publish(outcome):
            with self._lock:
                if self._closed:
                    return False
                self._job = replace(self._job, status="finished" if outcome.saved else "failed",
                                    message=outcome.message, details=outcome.warnings)
                self._advance()
                return True

        controller = ReferenceExportController(publish)
        return self._queue_job(action, lambda: controller.apply_if_current(controller.run(request)))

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

    def _submit_reference_edit(self, command: FrontendCommand) -> FrontendCommandReceipt:
        target = command.reference_edit_target
        if (not isinstance(target, ReferenceEditTarget) or not isinstance(target.key, ReferenceKey)
                or target.key.source_id != "user" or not isinstance(target.revision, str) or not target.revision
                or command.targets or command.selected_paths or any(value is not None for value in (
                    command.reference_source_id, command.reference_query, command.reference_fetch, command.reference_export_key,
                ))):
            return FrontendCommandReceipt("rejected", message="Choose a current User Library card.")
        if command.action_id == OPEN_REFERENCE_EDIT:
            if command.reference_json is not None or not any(
                item.key == target.key and item.revision == target.revision for item in self._export_candidates()
            ):
                return FrontendCommandReceipt("rejected", message="Choose the current revision of a User Library card.")
            self._reference_edit = None
        elif (self._reference_edit is None or self._reference_edit.target != target
              or not isinstance(command.reference_json, str)):
            return FrontendCommandReceipt("rejected", message="Open the reference editor before saving this card.")
        return self._queue_job(command.action_id, lambda: self._run_reference_edit(command))

    def _export_candidates(self) -> tuple[ReferenceCandidate, ...]:
        candidates = self._reference_search.candidates if self._reference_search is not None else ()
        if self._reference_saved is not None and not any(item.key == self._reference_saved.key for item in candidates):
            return (*candidates, self._reference_saved)
        return candidates

    def _submit_results(self, command):
        from vibrational_finder.cancellation import JobCancelled, checkpoint

        view = self._snapshot()
        action, document = command.action_id, self._document
        if action not in {a.id for a in view.actions}:
            return FrontendCommandReceipt("rejected", message="Choose a scientific results action for this project.")
        if command.selected_paths and action != OPEN_WORKFLOW:
            return FrontendCommandReceipt("rejected", message="This action uses saved project data.")
        if action in (LIST_ANALYSES, RUN_ANALYSIS):
            return self._submit_analysis(command, view, document)
        if action in CAPTURE_OPERATIONS:
            if command.targets:
                return FrontendCommandReceipt("rejected", message="Capture uses the current project selection.")
            spectrum = view.active_spectrum
            try:
                self._result_selection = CAPTURE_OPERATIONS[action](
                    ScientificResultsController(document), spectrum.id if spectrum else None,
                )
            except (OSError, ValueError) as exc:
                return FrontendCommandReceipt("rejected", message=str(exc))
            self._job = None
            self._advance()
            return FrontendCommandReceipt("accepted", message="Result added. Save the project to keep it.")
        if action == SUMMARIZE_SPECTRUM:
            source = next((a for a in view.scientific_results if command.targets == (a.ref,)
                           and a.ref.kind == "spectrum"), None)
            if source is None:
                return FrontendCommandReceipt("rejected", message="Choose a saved spectrum result.")

            def summarize():
                controller = ScientificResultsController(document)
                outputs = controller.prepare_summary(source)
                with self._lock:
                    result, _ = controller.save_summary(outputs)
                    self._result_selection = result
                    self._finish_job("Result added. Save the project to keep it.")

            return self._queue_job(action, summarize)

        def runtime():
            from vibrational_finder.plugin_host.background_releases import BackgroundReleases
            from vibrational_finder.plugin_host.pipeline_runtime import PipelineRuntime

            return PipelineRuntime(document, self._processing_releases or BackgroundReleases())

        if action == OPEN_WORKFLOW:
            if (command.targets or len(command.selected_paths) != 1
                    or not isinstance(command.selected_paths[0], str) or "\0" in command.selected_paths[0]
                    or Path(command.selected_paths[0]).suffix.lower() != ".json"):
                return FrontendCommandReceipt("rejected", message="Select a JSON workflow recipe.")

            def open_recipe():
                from vibrational_finder.io.workflow_recipe import read_workflow_recipe

                definition = read_workflow_recipe(Path(command.selected_paths[0]).absolute())
                methods = recipe_methods(definition, runtime())
                recipe = WorkflowSelection.from_definition(definition, definition.label, methods=methods)
                with self._lock:
                    checkpoint()
                    self._recipe = recipe
                    self._finish_job()

            self._recipe = None
            return self._queue_job(action, open_recipe)

        if action == LIST_WORKFLOWS:
            if command.targets:
                return FrontendCommandReceipt("rejected", message="List workflows without selecting a result.")

            def list_workflows():
                workflows = installed_workflows(runtime())
                with self._lock:
                    checkpoint()
                    self._workflows = workflows
                    message = "" if workflows else "No installed workflow is currently available."
                    self._finish_job(message)

            return self._queue_job(action, list_workflows)

        choices = self._workflows + ((self._recipe,) if self._recipe else ())
        if not command.targets:
            return FrontendCommandReceipt("rejected", message="Choose a workflow.")
        selected = next((w for w in choices if w.choice.target == command.targets[0]), None)
        available = {a.ref for a in view.scientific_results}
        if selected is None or any(ref not in available for ref in command.targets[1:]):
            return FrontendCommandReceipt("rejected", message="Choose a current workflow and saved inputs.")

        def run_workflow():
            from vibrational_finder.cancellation import current_task_progress

            executor = runtime()
            prepared = selected.prepare(executor, command.targets[1:], command.workflow_methods)
            def progress(completed, total, step):
                with self._lock:
                    if not self._closed and self._busy and not self._cancel.is_set():
                        updated = replace(self._job, completed=completed, total=total, message=step)
                        if updated != self._job:
                            self._job = updated
                            self._advance()

            observer = current_task_progress.set(progress)
            try:
                outcome = executor.run(prepared)
            finally:
                current_task_progress.reset(observer)
            with self._lock:
                checkpoint()
                if not executor.apply_if_current(outcome):
                    raise ValueError("The project or a method changed while executing the workflow.")
                self._workflow_outputs = outcome.result.outputs
                self._result_selection = self._workflow_outputs[0].artifact if self._workflow_outputs else None
                self._finish_job("Workflow finished. Save the project to keep its results.")

        self._workflow_outputs = ()
        return self._queue_job(action, run_workflow)

    def _finish_job(self, message=""):
        self._job = replace(self._job, status="finished", message=message)
        self._advance()

    def _refresh_plugin_ui(self):
        if self._closed or (self._busy and self._job_action != RUN_PLUGIN_ACTION):
            return
        try:
            stamp = _plugin_state_stamp(self._plugins.store)
        except OSError:
            return
        if stamp == self._plugin_stamp:
            return
        if self._busy:
            if not self._cancel.is_set():
                self._cancel.set()
                self._plugins.clear()
                self._advance()
            return
        previous = self._plugin_stamp
        self._plugin_stamp = stamp
        self._source_settings = self._reference_catalog = None
        self._reference_search = self._reference_search_source = self._reference_card = None
        self._band_search = None
        if self._fixed_plugin_registry or (previous[:2] == stamp[:2] and self._plugins.dispatcher is not None):
            self._plugins.replace_dispatcher(self._plugins.dispatcher)
            self._advance()
            return
        # Permission edits may grant trust to a package skipped during the last load.
        self._plugins.replace_dispatcher(None)

        from vibrational_finder.plugins.loading import load_observer
        observer = load_observer.get()
        errors = []

        def report(event):
            if observer:
                observer(event)
            if event.error:
                errors.append(f"{event.label} — {event.error}")
            with self._lock:
                if not self._closed and not self._cancel.is_set():
                    self._job = replace(self._job, completed=event.completed, total=event.total,
                                        message=event.line, plugin_load=event)
                    self._advance()

        def refresh():
            from vibrational_finder.cancellation import checkpoint

            dispatcher = self._plugins.load(progress=report, maintain=self._handshake is not None)
            with self._lock:
                checkpoint()
                self._plugins.replace_dispatcher(dispatcher)
                self._finish_job(" · ".join(errors))

        self._queue_job("raman.plugins.refresh-ui", refresh)

    def _submit_plugin_ui(self, command):
        from vibrational_finder.cancellation import checkpoint
        from vibrational_finder.plugin_host.background_releases import BackgroundReleases
        from vibrational_finder.plugin_host.presentation_work import PresentationWork, prepare_action

        if command.targets or command.selected_paths:
            return FrontendCommandReceipt("rejected", message="Use the plugin action's declared inputs.")
        if command.action_id == CLEAR_PLUGIN_LAYERS:
            if not self._plugins.layers:
                return FrontendCommandReceipt("rejected", message="There are no plugin overlays.")
            self._plugins.clear()
            self._advance()
            return FrontendCommandReceipt("accepted")
        view, document = self._snapshot(), self._document
        route = command.plugin_action
        if not isinstance(route, PluginActionRoute) or not any(
            item.enabled and item.route == replace(route, workspace_id=None) for item in view.plugin_actions
        ):
            return FrontendCommandReceipt("rejected", message="This plugin action is no longer available here.")
        dispatcher = self._plugins.dispatcher
        active = document.active_spectrum("plot") if document is not None else None
        try:
            run = prepare_action(dispatcher, route, document, active, command.parameters,
                                 lambda: self._processing_releases or BackgroundReleases())
        except (OSError, ValueError, RecursionError) as exc:
            return FrontendCommandReceipt("rejected", message=str(exc))

        def invoke():
            worker = PresentationWork(dispatcher)
            result = worker.complete(run)
            with self._lock:
                checkpoint()
                if not self._fixed_plugin_registry and _plugin_state_stamp(self._plugins.store) != self._plugin_stamp:
                    raise ValueError("The plugin selection or permissions changed during the action.")
                if (self._document is not document or (document is not None and (
                    document._generation is not run.generation or document.revision != run.revision
                    or document.active_spectrum("plot") is not active
                ))):
                    raise ValueError("The plugin result is no longer current.")
                worker.validate(run, result)
                self._plugins.apply_display(run, result, self._job.target, document)
                self._finish_job(" · ".join(result.notices) or "Plugin command finished.")

        self._plugin_route = route
        return self._queue_job(RUN_PLUGIN_ACTION, invoke)

    def _submit_analysis(self, command, view, document):
        from vibrational_finder.cancellation import checkpoint
        from vibrational_finder.plugin_host.background_releases import BackgroundReleases
        from vibrational_finder.plugin_host.custom_analysis_work import CustomAnalysisWork

        work = CustomAnalysisWork(document, self._processing_releases or BackgroundReleases())
        if command.action_id == LIST_ANALYSES:
            source = next((a for a in view.scientific_results if command.targets == (a.ref,)), None)
            if source is None:
                return FrontendCommandReceipt("rejected", message="Choose a saved scientific result.")

            def list_analyses():
                choices = tuple(analysis_choice(spec) for spec in work.methods_for(source.ref.kind))
                with self._lock:
                    checkpoint()
                    self._analyses = choices
                    self._finish_job("" if choices else "No approved analysis method accepts this result.")

            return self._queue_job(LIST_ANALYSES, list_analyses)

        chosen = next((a for a in self._analyses if a.method == command.analysis_method), None)
        if chosen is None or len(chosen.inputs) != len(command.targets):
            return FrontendCommandReceipt("rejected", message="Choose an approved method and its saved inputs.")
        inputs = (dict(zip((port.name for port in chosen.inputs), command.targets, strict=True))
                  if chosen.named_inputs else command.targets[0])

        def run_analysis():
            outcome = work.run(work.make_request(chosen.method, inputs, command.parameters))
            with self._lock:
                checkpoint()
                if not work.apply_if_current(outcome):
                    raise ValueError("The project or a method changed during the calculation.")
                self._result_selection = outcome.artifact.ref
                self._finish_job("Result added. Save the project to keep it.")

        return self._queue_job(RUN_ANALYSIS, run_analysis)

    def _submit_plugin_match(self, command):
        from vibrational_finder.cancellation import checkpoint
        from vibrational_finder.plugin_host.background_releases import BackgroundReleases
        from vibrational_finder.plugin_host.match_worker_work import MatchWorkerWork

        view = self._snapshot()
        if (view.active_spectrum is None or command.targets or command.selected_paths or command.reference_fetch
                or command.reference_source_id is not None):
            return FrontendCommandReceipt("rejected", message="Select a Raman measurement for Plugin Match.")
        releases = self._processing_releases or BackgroundReleases()
        if command.action_id == LIST_MATCH_METHODS:
            if command.reference_query is not None:
                return FrontendCommandReceipt("rejected", message="Choose a Match scorer before filtering references.")

            def list_methods():
                choices = match_methods(releases)
                with self._lock:
                    checkpoint()
                    self._match_methods = choices
                    self._finish_job("" if choices else "No approved Match scorer is installed.")

            return self._queue_job(LIST_MATCH_METHODS, list_methods)

        method = next((item.method for item in self._match_methods if item.method == command.analysis_method), None)
        if method is None:
            return FrontendCommandReceipt("rejected", message="Choose an approved Match scorer.")
        query = command.reference_query or ReferenceSearchRequest()
        work = MatchWorkerWork(self._document, releases, catalog=self._get_reference_catalog())

        def run():
            request = work.make_request(method, view.active_spectrum.id, query)
            outcome = work.run(request)
            with self._lock:
                checkpoint()
                if not work.apply_if_current(outcome):
                    raise ValueError("The project or a method changed during the calculation.")
                self._result_selection = outcome.artifacts[-1].ref
                self._finish_job("Plugin Match saved · Tools → Scientific results")

        return self._queue_job(Command.PLUGIN_MATCH, run)

    def _queue_job(self, action_id: str, operation: Callable[[], None]) -> FrontendCommandReceipt:
        job_id = ArtifactRef("job", uuid4().hex)
        self._cancel.clear()
        self._plugins.display = None
        self._job_action = action_id
        self._job = FrontendJob(job_id, _ACTIONS[action_id].label, "queued")
        self._advance()
        self._worker.submit(self._run_job, action_id, operation)
        return FrontendCommandReceipt("accepted", job=job_id)

    @property
    def _busy(self) -> bool:
        return self._job is not None and self._job.status in {"queued", "running"}

    def _advance(self) -> None:
        if self._document is not None and self._document._workbench is not None:
            self._document.workbench.changed()
        if self._processing and self._processing.state != frontend_processing.stamp(self._document):
            self._processing = None
        self._revision += 1
        if self._view is not None:
            self._previous_view = self._view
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
        pending = self._processing
        panels = ()
        phase_layers = ()
        phase_entries = ()
        reference_entries = ()
        editor = None
        phase_actions = ()
        accepted = False
        tree = ()
        numerical = False
        if document is not None:
            from vibrational_finder.project_model import observed_spectra

            active = document.active_spectrum("plot")
            spectra = observed_spectra(document.state)
            tree = project_tree_items(document.state, spectra=spectra)
            for trace in spectra:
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
                numerical = all(PathFinder.find_spec(package) is not None for package in ("numpy", "scipy"))
                profile = document.state.profile_states.get(active.id)
                accepted = bool(profile and profile.selected_results)
                sections = document.workbench.interface.processing_sections
                panel_key = (document._generation, active.id, profile.processing.revision if profile else 0, sections, numerical)
                if self._panel_cache is None or self._panel_cache[0] != panel_key:
                    if self._processing_releases is None:
                        from vibrational_finder.plugin_host.background_releases import BackgroundReleases
                        self._processing_releases = BackgroundReleases()
                    methods = available_methods(self._processing_releases)
                    self._panel_cache = (panel_key, tuple(
                        replace(bind_spectrum(p, spectrum.x, spectrum.y),
                                methods=panel_methods(p, methods),
                                preview_available=numerical or p.key == CALIBRATION_SECTION
                                or p.action != Command.PREVIEW_PROCESSING) for p in sections))
                panels = self._panel_cache[1]
                if bands:
                    tables.append(frontend_processing.band_table(active.id, document.state.sample_bands[active.id]))
                phase_actions = frontend_phases.available(profile)
                stamp = (document._generation, document.revision, active.id)
                if self._phase_view is None or self._phase_view[0] != stamp:
                    colors = document.state.candidate_colors
                    stored = phase_editor.stored_subtraction(document.state, active.id)
                    editor = phase_editor.editor_view(document.state, active.id, self._shape_registry,
                                                      document.workbench.interface.phase_display, stored=stored)
                    phase_layers, phase_entries = frontend_phases.plot_projection(
                        active, profile, colors, editor, document.state.ui.plot_view_settings,
                        stored=stored, observed_bands=document.state.sample_bands.get(active.id, ()),
                    )
                    self._phase_view = (
                        stamp, tuple(frontend_phases.tables(profile, colors)) if profile else (),
                        phase_layers, editor, phase_entries,
                    )
                tables.extend(self._phase_view[1])
                phase_layers = self._phase_view[2]
                editor = self._phase_view[3]
                phase_entries = self._phase_view[4]
            else:
                self._phase_view = None
                if document.state.working_references and active is None:
                    from vibrational_finder.apps.frontend_references_plot import reference_projection

                    accepted = True
                    tables.append(accepted_table(document.state.working_references,
                                                 document.state.visible_working_reference_keys,
                                                 document.state.candidate_colors, scored=False))
                    phase_layers, reference_entries = reference_projection(
                        None, document.state.working_references, document.state.visible_working_reference_keys,
                        document.state.candidate_colors, document.state.ui.plot_view_settings,
                    )
            presented = self._band_search
            if (presented is not None and presented.generation is document._generation
                    and presented.revision == document.revision
                    and presented.spectrum_id == document.state.active_spectrum_key):
                tables.append(presented.table)
        actions = []
        plugin_catalog = self._plugins.catalog(document, active, spectrum, bands)
        band_detection = pending.band_detection if pending is not None else None
        workspace = (workspace_view(document, active, spectrum, spectra=spectra, reveal_active=band_detection is not None)
                     if document is not None else None)
        legends = ()
        band_card = BandController(document).selected_card() if document is not None else None
        selected_band = band_card.target if band_card is not None else None
        band_plot = BandPlotView()
        if workspace is not None and (not (pending or background) or band_detection is not None):
            fitted = bool(band_detection is None and editor and editor.fitted and workspace.traces and active is not None
                          and workspace.traces[0].id == active.id)
            workspace, legends = workspace_legends(
                document.state, workspace, active, phase_entries, reference_entries, fitted=fitted,
                show_experiment=not fitted or any(trace.field == "experiment" and trace.checked for trace in editor.traces),
            )
            if band_detection is not None:
                band_plot = band_detection.plot(
                    ((trace.id, trace.spectrum.x, trace.spectrum.y, trace.offset) for trace in workspace.traces),
                    document.state.ui.plot_view_settings, plot_node=document.workbench.plot_node,
                )
            elif not fitted:
                band_plot = project_measured_bands(
                    ((trace.id, trace.spectrum.x, trace.spectrum.y, trace.offset) for trace in workspace.traces),
                    document.state.sample_bands, selected=selected_band, plot_node=document.workbench.plot_node,
                    editable_spectrum_id=active.id if active is not None else None,
                    **measured_band_options(document.state.ui.plot_view_settings,
                                            inspect=any(table.id == BAND_SEARCH_RESULTS for table in tables)),
                )
            if document.state.ui.plot_view_settings.get("mode_legend_visible"):
                from vibrational_finder.plot_legends import with_mode_key
                layers = (*phase_layers, *(layer for trace in workspace.traces for layer in trace.reference_layers))
                annotations = (*band_plot.labels, *(label for layer in layers for label in layer.annotations))
                legends = with_mode_key(legends, annotations, document.state.ui.plot_view_settings)
        plugin_layers = self._plugins.visible_layers(
            document, active, native=not (pending or background or active is not None and workspace and (
                workspace.normalized or workspace.stacked
            )),
        )
        if self._busy and self._job_action == RUN_PLUGIN_ACTION and not self._cancel.is_set():
            actions.append(_ACTIONS[CANCEL_PLUGIN_ACTION])
        if self._busy and self._job_action == MAINTAIN_SOURCE and not self._cancel.is_set():
            actions.append(_ACTIONS[CANCEL_SOURCE_OPERATION])
        if self._busy and self._job_action in (RUN_MATCH, RUN_GAIN, ACCEPT_PHASE, REMOVE_PHASE) and not self._cancel.is_set():
            actions.append(_ACTIONS[CANCEL_PHASE_SEARCH])
        if self._busy and self._job_action == RUN_WORKFLOW and not self._cancel.is_set():
            actions.append(_ACTIONS[CANCEL_WORKFLOW])
        if self._busy and self._job_action in (RUN_ANALYSIS, Command.PLUGIN_MATCH) and not self._cancel.is_set():
            actions.append(_ACTIONS[CANCEL_ANALYSIS])
        if self._busy and self._job_action in (IMPORT_SPECTRUM, Command.IMPORT_FOLDER) and not self._cancel.is_set():
            actions.append(_ACTIONS[Command.CANCEL_IMPORT])
        if not self._busy:
            if (band_plot.markers and not band_plot.preview) or bands:
                actions.append(_ACTIONS[SELECT_BAND])
            if band_plot.add_target is not None:
                actions.append(_ACTIONS[ADD_PLOT_BAND])
            if band_plot.markers and not band_plot.preview:
                actions.extend((_ACTIONS[MOVE_PLOT_BAND], _ACTIONS[DELETE_PLOT_BAND]))
            if legends:
                actions.append(_ACTIONS[MOVE_PLOT_LEGEND])
            actions.extend(_ACTIONS[a] for a in SOURCE_ACTIONS if a != CANCEL_SOURCE_OPERATION)
            if any(item.enabled for item in plugin_catalog.actions):
                actions.append(_ACTIONS[RUN_PLUGIN_ACTION])
            if self._plugins.layers:
                actions.append(_ACTIONS[CLEAR_PLUGIN_LAYERS])
            if document is None:
                actions.append(_ACTIONS[APPEARANCE])
            if accepted:
                actions.extend(ACCEPTED_ACTIONS.values())
                if active is None:
                    actions.append(_ACTIONS[REMOVE_PHASE])
            if document is None or not document.dirty:
                actions.append(_ACTIONS[Command.PROJECT_NEW])
                actions.append(_ACTIONS[OPEN_PROJECT])
            actions.append(_ACTIONS[IMPORT_SPECTRUM])
            actions.append(_ACTIONS[Command.IMPORT_FOLDER])
            if document is not None:
                actions.extend(_ACTIONS[key] for key in document.workbench.history_actions())
                actions.append(_ACTIONS[SAVE_PROJECT])
                actions.extend(_ACTIONS[a] for a in (OPEN_WORKFLOW, LIST_WORKFLOWS))
                actions.extend(_ACTIONS[a] for a in available_capture(
                    ScientificResultsController(document), active.id if active else None,
                ))
                if self._workflows or self._recipe:
                    actions.append(_ACTIONS[RUN_WORKFLOW])
                if any(a.ref.kind == "spectrum" for a in document.state.artifacts):
                    actions.append(_ACTIONS[SUMMARIZE_SPECTRUM])
                if document.state.artifacts:
                    actions.append(_ACTIONS[LIST_ANALYSES])
                if self._analyses:
                    actions.append(_ACTIONS[RUN_ANALYSIS])
                actions.extend(WORKSPACE_ACTIONS.values())
                if document.can_undo_import:
                    actions.append(_ACTIONS[UNDO_IMPORT])
                if spectrum is not None:
                    actions.extend(_ACTIONS[a] for a in (EDIT_MEASUREMENT, LIST_MATCH_METHODS))
                    if self._match_methods:
                        actions.append(_ACTIONS[Command.PLUGIN_MATCH])
                    actions.extend(_ACTIONS[a] for a in phase_actions)
                    if editor.rows and not pending and not background:
                        actions.append(_ACTIONS[SET_PHASE_DISPLAY])
                        if DECONVOLVE in phase_actions:
                            actions.append(_ACTIONS[PEAK_SHAPE])
                    actions.append(_ACTIONS[Command.ADD_BAND])
                    if bands:
                        actions.extend((_ACTIONS[Command.EDIT_BAND], _ACTIONS[Command.DELETE_BAND]))
                    if numerical:
                        actions.append(_ACTIONS[REFRESH_METHODS])
                        if editor.fitted and editor.removed and not pending and not background:
                            actions.append(_ACTIONS[SAVE_PHASE_OUTPUT])
                    actions.extend((_ACTIONS[Command.CALIBRATE_AXIS], _ACTIONS[Command.PREVIEW_PROCESSING]))
                    if pending:
                        actions.extend((_ACTIONS[Command.APPLY_PROCESSING], _ACTIONS[Command.CANCEL_PROCESSING]))
                    current = document.state.profile_states.get(active.id)
                    if current is not None and current.processing.redo:
                        actions.append(_ACTIONS[Command.REDO_PROCESSING])
                    if current is not None and (operations := current.processing.operations):
                        from vibrational_finder.processing_controller import can_replay_axis_only

                        if numerical or operations[-1].materialized is not None or can_replay_axis_only(operations[:-1]):
                            actions.append(_ACTIONS[Command.UNDO_PROCESSING])
                        actions.append(_ACTIONS[Command.RESET_PROCESSING])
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
            if any(item.key.source_id == "user" and item.revision for item in self._export_candidates()):
                actions.append(_ACTIONS[OPEN_REFERENCE_EDIT])
            if self._reference_edit is not None:
                actions.append(_ACTIONS[UPDATE_REFERENCE])
        self._view = FrontendView(
            revision=self._revision,
            context=UIContext(has_project=document is not None, spectrum=spectrum, bands=bands, artifacts=tuple(refs)),
            project_title=document.state.project_name if document is not None else None,
            project_tree=tree,
            project_modified=document.dirty if document is not None else False,
            needs_save_on_close=document is not None and document.needs_save_on_close,
            actions=tuple(actions),
            tables=tuple(tables),
            layers=(pending.layers + (phase_layers if band_detection is not None else ()) if pending else
                    background.layers if background is not None else phase_layers + plugin_layers),
            menus=plugin_catalog.menus,
            panels=plugin_catalog.panels,
            workspaces=plugin_catalog.workspaces,
            plugin_actions=plugin_catalog.actions,
            plugin_display=self._plugins.display,
            plugin_running=self._plugin_route if self._busy and self._job_action == RUN_PLUGIN_ACTION else None,
            processing_panels=panels,
            processing_preview=pending.view if pending else None,
            phase_editor=editor,
            phase_search_options=frontend_phases.read_options(document.state) if document is not None else None,
            measurement=measurement_view(document.state, active) if spectrum is not None else None,
            scientific_results=document.state.artifacts if document is not None else (),
            result_selection=self._result_selection,
            workflows=tuple(w.choice for w in self._workflows),
            workflow_recipe=self._recipe.choice if self._recipe else None,
            workflow_outputs=self._workflow_outputs,
            analyses=self._analyses,
            match_methods=self._match_methods,
            jobs=(self._job,) if self._job is not None else (),
            project_has_path=document is not None and document.path is not None,
            reference_sources=self._reference_sources,
            source_settings=self._source_rows,
            source_selection=self._source_selection,
            reference_search=self._reference_search,
            reference_card=self._reference_card,
            reference_saved=self._reference_saved,
            reference_edit=self._reference_edit,
            reference_formats=self._reference_formats,
            background_preview=background.target if background is not None else None,
            active_spectrum=ArtifactRef("spectrum", active.id) if active is not None else None,
            workspace=workspace,
            legends=legends,
            band_plot=band_plot,
            selected_band=selected_band,
            band_card=band_card,
            map_series=map_series(document.state.maps) if document is not None else (),
            map_count=len(document.state.maps) if document is not None else 0,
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
            elif action_id in _REFERENCE_EDITS:
                message = str(exc) if isinstance(exc, ValueError) else "Could not access the Raman User Library."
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
        elif path is not None:
            warnings: list[str] = []
            trace = _load_observed(path, on_warning=warnings.append)
            self._finish_import(trace, " · ".join(warnings), metadata)

    def _run_batch_import(self, paths, metadata, *, folder):
        from vibrational_finder.cancellation import checkpoint
        from vibrational_finder.project_document import ProjectDocument
        from vibrational_finder.project_import_commands import apply_project_import, import_status, prepare_project_import

        if folder and not paths[0].is_dir():
            raise ValueError("Select a folder containing Raman spectra.")
        if not folder and any(path.is_dir() or path.suffix.lower() in PROJECT_SUFFIXES for path in paths):
            raise ValueError("Select Raman spectrum files for this import.")
        prepared = prepare_project_import(paths)
        with self._lock:
            checkpoint()
            document = self._document or ProjectDocument(new_project_with_plot_defaults())
            result = apply_project_import(document, prepared, metadata=metadata)
            if not result.imported_ids:
                raise ValueError(result.failures[0] if result.failures else "No Raman spectra found.")
            if self._document is None:
                self._replace_document(document)
            self._background_preview = None
            self._finish_job(import_status(result))

    def _get_reference_catalog(self) -> LocalReferenceCatalog:
        from vibrational_finder.services.local_reference_catalog import LocalReferenceCatalog

        catalog = self._reference_catalog
        if catalog is None:
            project = self._document.state if self._document is not None else None
            catalog = self._reference_catalog = LocalReferenceCatalog(project=project, settings=self._get_source_settings())
        return catalog

    def _get_source_settings(self):
        if self._source_settings is None:
            from vibrational_finder.core.app_paths import app_data_root
            from vibrational_finder.plugin_api.data import REFERENCE_SOURCE_SLOT
            from vibrational_finder.plugins import SOURCE, PluginRegistry
            from vibrational_finder.plugins.installed_loader import load_installed_plugins
            from vibrational_finder.plugins.package_store import PluginStore
            from vibrational_finder.project_state import ProjectUiState
            from vibrational_finder.services.source_settings import SourceSettings
            from vibrational_finder.services.spectroscopy_source_catalog import SpectroscopySourceCatalog, default_source_descriptors

            registry = PluginRegistry()
            load_installed_plugins(
                PluginStore(app_data_root() / "plugins"), registry,
                only_slots=frozenset({SOURCE, REFERENCE_SOURCE_SLOT}),
            )
            state = self._document.state if self._document is not None else None
            catalog = SpectroscopySourceCatalog(state.ui if state is not None else ProjectUiState(), state,
                                               default_source_descriptors(registry))
            settings = SourceSettings(catalog)
            settings.sync()
            self._source_settings = settings
        return self._source_settings

    def _submit_source_settings(self, command):
        from vibrational_finder.interface_model import database_guide as db

        action = command.action_id
        identifier, values = command.reference_source_id, command.parameters
        installing = action == MAINTAIN_SOURCE and values.get("operation") in ("install_zip", "install_rds")
        if command.targets or (command.selected_paths and not installing) or command.reference_query is not None or command.reference_fetch is not None:
            return FrontendCommandReceipt("rejected", message="Choose a database management operation.")
        if action == LIST_SOURCE_SETTINGS:
            valid = identifier is None
        elif action == CONNECT_SOURCE:
            valid = isinstance(command.source_connection, SourceConnection)
        elif action == SET_SOURCE_ENABLED:
            valid = values.keys() == {"enabled"} and type(values["enabled"]) is bool
        elif installing:
            from vibrational_finder.services.source_settings import source_id
            rds = values["operation"] == "install_rds"
            allowed = ("OpenSpecy",) if rds else ("RRUFF", "ROD", "WURM", "Oulu CRD")
            valid = (identifier in {source_id(name) for name in allowed} and values.keys() == {"operation", "package"}
                     and len(command.selected_paths) == 1 and isinstance(command.selected_paths[0], str)
                     and Path(command.selected_paths[0]).suffix.lower() == (".rds" if rds else ".zip")
                     and any(row.id == identifier and any(p.key == values["package"] for p in row.packages)
                             for row in self._source_rows))
        elif action == MAINTAIN_SOURCE and values.get("operation") == db.OPERATION:
            try:
                choices = db.requested_sources(values)
            except ValueError as exc:
                return FrontendCommandReceipt("rejected", message=str(exc))
            if not db.downloads_enabled():
                return FrontendCommandReceipt("rejected", message=db.NO_NETWORK)
            if identifier is not None or not {c.source_id for c in choices}.issubset(row.id for row in self._source_rows):
                return FrontendCommandReceipt("rejected", message=db.UNAVAILABLE)
            return self._queue_job(action, lambda: self._run_source_settings(command, downloads=choices))
        elif action == MAINTAIN_SOURCE:
            valid = (values.keys() in ({"operation"}, {"operation", "package"})
                     and values["operation"] in ("update", "clear", "build_index", "clear_index")
                     and isinstance(values.get("package", ""), str))
        else:
            valid = action == DISCONNECT_SOURCE
        if identifier is not None and not any(row.id == identifier for row in self._source_rows):
            valid = False
        if action not in (LIST_SOURCE_SETTINGS, CONNECT_SOURCE) and identifier is None:
            valid = False
        if not valid:
            return FrontendCommandReceipt("rejected", message="Choose a current source and a valid operation.")
        return self._queue_job(action, lambda: self._run_source_settings(command))

    def _run_source_settings(self, command, *, downloads=()):
        from vibrational_finder.cancellation import JobCancelled, checkpoint
        from vibrational_finder.interface_model import database_guide as db
        from vibrational_finder.services.source_management import source_operation_message
        from vibrational_finder.services.source_settings import source_id

        def progress(label):
            with self._lock:
                checkpoint()
                self._job = replace(self._job, message=label)
                self._advance()

        settings = self._get_source_settings()
        settings.sync()
        identifier = command.reference_source_id
        name = settings.name_for(identifier) if identifier is not None else None
        action, values = command.action_id, command.parameters
        message = ""
        if action == CONNECT_SOURCE:
            name = settings.connect(command.source_connection, replace_name=name)
        elif action == SET_SOURCE_ENABLED:
            settings.set_enabled(name, values["enabled"], document=self._document)
        elif action == DISCONNECT_SOURCE:
            settings.disconnect(name)
            name = None
        elif downloads:
            message = db.download_collections(settings, downloads, progress)
            name = downloads[0].name
        elif action == MAINTAIN_SOURCE:
            operation = values["operation"]
            try:
                package = values.get("package") or None
                if operation in ("install_zip", "install_rds"):
                    package = (package, command.selected_paths[0])
                result = db.maintain(settings, name, operation, package, progress)
            except JobCancelled:
                raise
            except Exception as exc:
                if operation == "update" and (name in db.EXTRA or any(item.name == name for item in db.SOURCES)):
                    raise RuntimeError(db.retry_message(name)) from exc
                raise
            message = source_operation_message(name, operation, result)
        rows = settings.rows(refresh=action == LIST_SOURCE_SETTINGS)
        sources = self._get_reference_catalog().sources(managed_rows=rows)
        with self._lock:
            checkpoint()
            self._source_rows = rows
            self._reference_sources = sources
            self._source_selection = source_id(name) if name is not None else None
            self._reference_catalog = None
            self._reference_search = self._reference_search_source = self._reference_card = None
            self._band_search = None
            self._finish_job(message)

    def _run_reference_operation(self, command: FrontendCommand) -> None:
        if command.action_id == LIST_REFERENCE_FORMATS:
            self._list_reference_formats()
            return
        catalog = self._get_reference_catalog()
        self._get_source_settings().sync()
        sources = search = card = None
        if command.action_id == LIST_REFERENCE_SOURCES:
            sources = catalog.sources(managed_rows=self._get_source_settings().rows(inspect=False))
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

    def _run_reference_edit(self, command: FrontendCommand) -> None:
        from vibrational_finder.services.reference_card_io import decode_reference_json

        catalog = self._get_reference_catalog()
        target = command.reference_edit_target
        if command.action_id == OPEN_REFERENCE_EDIT:
            draft = catalog.open_user_edit(target)
            saved = None
        else:
            draft = None
            saved = catalog.save_user_card(decode_reference_json(command.reference_json.encode("utf-8")), target)
        with self._lock:
            if self._closed or self._job is None:
                return
            self._reference_edit = draft
            if saved is not None:
                self._publish_user_card(saved)
            self._finish_job("Reference saved." if saved is not None else "")

    def _publish_user_card(self, saved: ReferenceCandidate) -> None:
        from vibrational_finder.interface_model.reference_browsing import ENABLED_REFERENCE_SOURCES
        from vibrational_finder.services.editable_reference import USER_LIBRARY_NAME

        self._reference_saved = saved
        self._reference_sources = ()
        self._band_search = None
        if self._source_settings is not None:
            self._source_settings.catalog.refresh(USER_LIBRARY_NAME)
        if self._reference_search_source in ("user", ENABLED_REFERENCE_SOURCES):
            self._reference_search = self._reference_search_source = self._reference_card = None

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
                self._publish_user_card(saved)
            self._job = replace(self._job, status="finished")
            self._advance()

    def _replace_document(self, document: ProjectDocument) -> None:
        self._phase_controller = None
        if self._document is not None:
            self._document.close_workbench()
        self._document = document
        self._plugins.clear()
        self._result_selection = None
        self._workflows = self._workflow_outputs = ()
        self._recipe = None
        self._analyses = ()
        self._match_methods = ()
        self._phase_view = None
        self._background_preview = None
        self._band_search = None
        self._reference_catalog = None
        self._source_settings = None
        self._source_rows = ()
        self._source_selection = None
        self._reference_sources = ()
        self._reference_search = None
        self._reference_search_source = None
        self._reference_card = None
        self._reference_edit = None

    def _finish_open(self, document: ProjectDocument) -> None:
        with self._lock:
            if self._closed or self._job is None:
                return
            self._replace_document(document)
            message = ("Legacy project opened. Save it as a new file." if document.state._legacy_archive else
                       "Earlier version opened. Save to create a new version." if document.dirty else "")
            self._job = replace(self._job, status="finished", message=message)
            self._advance()

    def _finish_import(self, trace: ObservedSpectrum, message: str = "", metadata=None) -> None:
        from vibrational_finder.cancellation import checkpoint
        from vibrational_finder.project_document import ProjectDocument

        with self._lock:
            if self._closed or self._job is None:
                return
            checkpoint()
            if self._document is None:
                document = ProjectDocument(new_project_with_plot_defaults())
            else:
                document = self._document
            document.import_observed(trace, metadata=metadata)
            self._background_preview = None
            if self._document is None:
                self._replace_document(document)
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
    if any(path.suffix.lower() in PROJECT_SUFFIXES for path in paths):
        if len(paths) != 1:
            raise ValueError("Open one .rpff or .scp project at a time; import measurements after opening it.")
        return _open_document(paths[0])

    from vibrational_finder.project_document import ProjectDocument
    from vibrational_finder.project_model import append_observed_spectrum

    state = new_project_with_plot_defaults()
    for path in paths:
        trace = _load_observed(path, on_warning=lambda warning: warnings.append(f"{path.name}: {warning}"))
        append_observed_spectrum(state, trace)
    return ProjectDocument(state)


def _open_document(path: Path, *, revision=None) -> ProjectDocument:
    from vibrational_finder.io.project_io import load_project
    from vibrational_finder.project_document import ProjectDocument

    state = load_project(path, revision=revision, lazy=True)
    document = ProjectDocument(state, path=None if state._legacy_archive else path)
    if revision is not None:
        document.mark_changed()
    return document


def _load_observed(path: Path, *, on_warning: Callable[[str], None] | None = None) -> ObservedSpectrum:
    from vibrational_finder.io.xy_loader import load_raman_spectrum
    from vibrational_finder.models import ObservedSpectrum

    trace = load_raman_spectrum(path, on_warning=on_warning)
    if not isinstance(trace, ObservedSpectrum) or not trace.x:
        raise ValueError(f"Not a usable observed Raman spectrum: {path.name}")
    return trace
