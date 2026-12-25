"""Run accepted Finder desktop requests. No toolkit or window types cross the Core boundary."""

from __future__ import annotations

from collections.abc import Iterable

from .apps.frontend_workspace import apply_workspace_edit
from .interface_model.commands import Command
from .interface_model.desktop_commands import DesktopRequest
from .interface_model.elements import ElementFilter
from .interface_model.processing import CALIBRATION_SECTION
from .plugin_api.common import ArtifactRef
from .plugin_api.frontend import FrontendCommand
from .project_document import ProjectDocument
from .project_tree_commands import project_tree_items


class DesktopCommands:
    """One controller per desktop. Resolve the current project on every event.

    The host supplies native dialogs, rendering and existing Finder services.
    Never interpret an incoming command or a plugin identifier as a method name.
    """

    def __init__(self, document: ProjectDocument, host):
        self.document = document
        self.host = host
        self._tools: dict[str, frozenset[str]] = {}
        self._closed = False

    def close(self) -> None:
        self._closed = True
        self._tools.clear()

    def set_tools(self, source: str, keys: Iterable[str]) -> None:
        self._tools[source] = frozenset(keys)

    def invoke(self, source: str, command: Command, value=None, *, expected=None) -> bool:
        if self._closed:
            return False
        if command == Command.PLUGIN_TOOL and value not in self._tools.get(source, ()):
            return False
        desk = self.document.workbench
        request = desk.dispatch(source, command, value, expected=expected)
        # A dialog can re-enter the event loop or replace this document.
        # All service calls must be outside the Core action's write guard.
        self._execute(request)
        return True

    def _execute(self, request: DesktopRequest) -> None:
        host = self.host
        value = request.value
        match request.command:
            case Command.UNDO_PROJECT | Command.REDO_PROJECT:
                host.navigate_project("undo" if request.command == Command.UNDO_PROJECT else "redo")
            case Command.PROJECT_NEW:
                host.request_new_project()
            case Command.PROJECT_OPEN:
                host.request_open_project()
            case Command.PROJECT_HISTORY:
                host.request_open_project(history=True)
            case Command.PROJECT_SAVE:
                host.request_save_project()
            case Command.PROJECT_SAVE_AS:
                host.request_save_project(save_as=True)
            case Command.IMPORT_SPECTRUM:
                host.request_import_data()
            case Command.RAMAN_MAPS:
                host.request_raman_maps()
            case Command.IMPORT_FOLDER:
                host.request_import_folder()
            case Command.CANCEL_OPEN:
                host._cancel_project_open()
            case Command.CANCEL_IMPORT:
                host._cancel_folder_import()
            case Command.PROJECT_PLUGINS:
                host._show_project_plugin_notice()
            case Command.EXPORT_FIGURE:
                host.request_publication_export()
            case Command.ADD_REFERENCE:
                host.request_reference()
            case Command.ADD_SERIES:
                self._add_series()
            case Command.MOVE_UP | Command.MOVE_DOWN:
                target = value or host.current_tree_object()
                if target and self._tree_edit(request.command, target):
                    host.refresh_tree_selection(*target)
            case Command.MOVE_TO_SERIES:
                if self._tree_edit(request.command, ("spectrum", value[0]), series=value[1]):
                    host.refresh_tree_selection("spectrum", value[0])
            case Command.RENAME_ITEM | Command.DELETE_ITEM:
                self._edit_item(request.command, *value)
            case Command.UNDO_PROCESSING:
                host.undo_active_processing()
            case Command.REDO_PROCESSING:
                host.redo_active_processing()
            case Command.RESET_PROCESSING:
                host.reset_active_processing()
            case Command.PREVIEW_PROCESSING:
                host.preview_active_processing()
            case Command.APPLY_PROCESSING:
                host.apply_active_processing()
            case Command.CANCEL_PROCESSING:
                host.cancel_processing_preview()
            case Command.SAVE_PHASE_OUTPUT:
                host._save_phase_output()
            case Command.ADD_BAND | Command.DELETE_BAND | Command.EDIT_BAND:
                self._manual_band(request.command, value)
            case Command.PEAK_SHAPE:
                host._set_phase_peak_shape(*value)
            case Command.SET_PHASE_DISPLAY:
                from vibrational_finder.interface_model.phase_editor import editor_view, set_display

                state = self.document.state
                editor = editor_view(state, state.active_spectrum_key, display=self.document.workbench.interface.phase_display)
                if set_display(self.document, editor, value):
                    host.sync_phase_display(value["field"], value["visible"])
            case Command.FIT_PLOT:
                host.fit_active_plot()
            case Command.PLOT_SETTINGS:
                host._show_plot_settings()
            case Command.EDIT_LAYOUT:
                host._set_workspace_layout_editable(value)
            case Command.INTERFACE_SCALE:
                host._set_interface_scale(value)
            case Command.FULLSCREEN:
                host.set_fullscreen(value)
            case Command.INSTRUMENTS | Command.SPECTRAL_SETTINGS:
                host.manage_instruments()
            case Command.SHOW_PROCESSING:
                host.show_sidebar("processing")
            case Command.SHOW_ACCEPTED:
                host.show_sidebar("elements")
            case Command.BAND_SEARCH:
                self._toggle_bands()
            case Command.IDENTIFY:
                host.hide_search_setup()
                host._set_search_mode("auto")
                host.start_match(auto_match=True)
            case Command.SEARCH_SETTINGS:
                host._show_auto_search_setup()
            case Command.PLUGIN_MATCH:
                host._show_plugin_match()
            case Command.NEXT_COMPONENT:
                host.start_residual_search()
            case Command.SEARCH_CURRENT:
                self._search(value)
            case (Command.CLEAR_SEARCH | Command.TOGGLE_EXCLUSIONS | Command.REQUIRE_ELEMENT
                  | Command.EXCLUDE_ELEMENT | Command.PAINT_ELEMENTS):
                self._update_elements(request.command, value)
            case Command.SEARCH_CANDIDATES:
                host.start_match(value)
            case Command.CANCEL_SEARCH:
                host._cancel_analysis_jobs()
            case Command.PREVIEW_CANDIDATE:
                host.preview_candidate(value)
            case Command.ACCEPT_CANDIDATE:
                host.accept_candidate(value)
            case Command.SET_RESULT_VISIBLE:
                host._set_component_visible(*value)
            case Command.RESULT_COLOR:
                host._change_component_color(value)
            case Command.REMOVE_RESULT:
                host._remove_component(value)
            case Command.CLEAR_RESULTS:
                host._clear_components()
            case Command.EXPORT_REFERENCES:
                keys, suffix = value
                if request.source == "candidates":
                    host._export_candidate_references(tuple(keys), suffix)
                else:
                    host._export_selected_references(tuple(keys), suffix)
            case Command.MANAGE_DATABASES:
                host._show_source_settings()
            case Command.MANAGE_PLUGINS:
                host._show_plugin_manager()
            case Command.SCIENTIFIC_RESULTS:
                host._show_scientific_results()
            case Command.DESKTOP_INTERFACE:
                host.show_frontend_settings()
            case (Command.SHOW_HELP | Command.LEARN_FINDER | Command.QUICK_HELP | Command.DEMO |
                  Command.OFFLINE_HELP | Command.EXPLAIN_RESULT | Command.DATABASE_GUIDE):
                from .interface_model.learning import HELP_PAGES
                host._context_help.open(HELP_PAGES[request.command])
            case Command.CONTEXT_HELP:
                host.set_context_help(value)
            case Command.CHECK_UPDATES:
                host.check_updates()
            case Command.OPEN_SECTION:
                host.show_processing_section(value)
            case Command.CLOSE_SECTION:
                host._processing_section_collapsed(value)
            case Command.CALIBRATE_AXIS:
                host.show_processing_section(CALIBRATION_SECTION)
                host._sync_transform_indicators()
            case Command.ALL_OBSERVED_BLACK:
                host._set_plot_layer_visible("all_observed_black", value)
            case Command.CANDIDATE_PROFILE:
                host._set_candidate_profile_visible(value)
            case Command.MARKERS_ONLY:
                host._show_markers_only()
            case Command.PLUGIN_TOOL:
                host._invoke_plugin_tool(value)
            case Command.PLUGIN_EXPORT:
                host.request_plugin_data_export()
            case Command.PLUGIN_ANALYSIS:
                host._choose_plugin_analysis()
            case Command.CANCEL_PLUGIN_ANALYSIS:
                host._cancel_plugin_analysis()
            case Command.PLUGIN_WORKSPACE:
                host._choose_plugin_workspace()
            case Command.CLEAR_OVERLAYS:
                host._clear_plugin_overlays()
            case _:
                raise ValueError(f"No Finder operation for {request.command}")

    def _tree_edit(self, action, target=None, **params):
        doc = self.document
        targets = (ArtifactRef(*target),) if target else ()
        return apply_workspace_edit(doc, FrontendCommand(action, doc.revision, params, targets))

    def _add_series(self) -> None:
        document = self.document
        generation, revision = document._generation, document.revision
        name = self.host.ask_series_name(f"Series {len(document.state.series) + 1}")
        if (self._closed or document._generation is not generation or document.revision != revision
                or not name or not name.strip()):
            return
        if self._tree_edit(Command.ADD_SERIES, name=name):
            self.host.refresh_tree_selection("series", document.state.series[-1].id)

    def _edit_item(self, action, kind, key):
        doc = self.document
        generation, revision = doc._generation, doc.revision
        target = ArtifactRef(kind, key)
        item = next((item for item in project_tree_items(doc.state) if item.target == target), None)
        deleting = action == Command.DELETE_ITEM
        if item is None or (deleting and not item.deletable):
            return
        answer = self.host.confirm_delete(kind, item.name) if deleting else self.host.ask_new_name(item.name)
        if self._closed or not answer or doc._generation is not generation or doc.revision != revision:
            return
        active = doc.state.active_spectrum_key
        request = FrontendCommand(action, revision, targets=(target,), parameters={} if deleting else {"name": answer})
        if apply_workspace_edit(doc, request):
            if deleting:
                self.host.refresh_tree_selection(active_changed=active != doc.state.active_spectrum_key, removed_kind=kind)
            else:
                self.host.refresh_tree_selection(kind, key)

    def _manual_band(self, command, value):
        spectrum = self.document.active_spectrum()
        if spectrum is None or not self.host.band_editor_active(spectrum.id):
            return
        controller = self.host.band_controller
        row = None
        try:
            row = value[0] if command is Command.EDIT_BAND else value
            controller.edit_row(spectrum.id, command, value)
        except (ValueError, TypeError, IndexError) as exc:
            self.host.render_band_change(row, error=str(exc))
            return
        self.host.render_band_change(row, edited=command is Command.EDIT_BAND)

    def _update_elements(self, command, value):
        if command is Command.CLEAR_SEARCH:
            self.host._cancel_analysis_jobs()
            self.host._clear_candidate_preview()
            if self.document.analysis_mode != "bands":
                self.host._set_search_mode("search")
            self.host.clear_search_view()
        else:
            self.host._cancel_reference_browse()
        selection = ElementFilter.read(self.document.state.ui)
        selection.change(command, value)
        selection.store(self.document)
        self.host._restore_composition_filter_from_project()

    def _toggle_bands(self) -> None:
        host = self.host
        if self.document.analysis_mode == "bands":
            host._cancel_analysis_jobs()
            host._set_search_mode("search")
        elif self.document.active_spectrum() is None:
            host.search_unavailable("Import or select a Raman spectrum first")
        else:
            host._cancel_analysis_jobs()
            host._set_search_mode("bands")
            host.show_processing_section("bands")
            host.show_sidebar("processing")

    def _search(self, query: str) -> None:
        mode = self.document.analysis_mode
        if mode == "search":
            self.host._browse_reference_sources(query)
            return
        if mode == "bands":
            spectrum = self.document.active_spectrum()
            if spectrum is None or not self.document.state.sample_bands.get(spectrum.id):
                self.host.search_unavailable("Detect or add at least one Raman band before Band search")
                return
        self.host.start_match(query, auto_match=mode in {"auto", "bands"})
