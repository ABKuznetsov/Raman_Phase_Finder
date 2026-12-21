"""Translate native events to Finder requests and display their results."""
from __future__ import annotations

from functools import partial
from weakref import ref

from PySide6.QtWidgets import QInputDialog, QMessageBox

from vibrational_finder.interface_model.language import tr
from vibrational_finder.interface_model.commands import Command


class DesktopBindingsMixin:
    def _bind_desktop_commands(self) -> None:
        invoke = self.desktop_commands.invoke
        self.top_toolbar.bind_commands(invoke)
        self._project_open_cancel.clicked.connect(lambda: invoke("project", Command.CANCEL_OPEN))
        self._project_plugin_notice.clicked.connect(lambda: invoke("project", Command.PROJECT_PLUGINS))
        self._folder_import_escape.activated.connect(partial(invoke, "project", Command.CANCEL_IMPORT))
        tree = self.project_tree
        tree.object_rename_requested.connect(lambda kind, key: invoke("project", Command.RENAME_ITEM, (kind, key)))
        tree.object_delete_requested.connect(lambda kind, key: invoke("project", Command.DELETE_ITEM, (kind, key)))
        tree.object_move_to_series_requested.connect(
            lambda kind, key, target: invoke("project", Command.MOVE_TO_SERIES, (key, target))
            if kind == "spectrum" else None
        )
        tree.object_reorder_requested.connect(
            lambda kind, key, step: invoke("project", Command.MOVE_UP if step < 0 else Command.MOVE_DOWN, (kind, key))
        )
        self.spectrum_plot.getViewBox().full_range_callback = partial(invoke, "plot", Command.FIT_PLOT)
        add = partial(invoke, "project", Command.ADD_SERIES)
        self.project_tree.series_create_requested.connect(add)
        self.project_controls.addSeriesRequested.connect(add)
        self.project_controls.moveRequested.connect(
            lambda step: invoke("project", Command.MOVE_UP if step < 0 else Command.MOVE_DOWN)
        )
        self.composition_panel.exclusionModeToggleRequested.connect(partial(invoke, "elements", Command.TOGGLE_EXCLUSIONS))
        self.composition_panel.resetRequested.connect(partial(invoke, "elements", Command.CLEAR_SEARCH))
        self.composition_panel.requiredElementToggled.connect(partial(invoke, "elements", Command.REQUIRE_ELEMENT))
        self.composition_panel.excludedElementToggled.connect(partial(invoke, "elements", Command.EXCLUDE_ELEMENT))
        self.composition_panel.elementsPainted.connect(
            lambda symbols, state: invoke("elements", Command.PAINT_ELEMENTS, (symbols, state))
        )
        candidates = self.candidate_workspace
        candidates.previewRequested.connect(partial(invoke, "candidates", Command.PREVIEW_CANDIDATE))
        candidates.acceptRequested.connect(partial(invoke, "candidates", Command.ACCEPT_CANDIDATE))
        candidates.exportRequested.connect(
            lambda keys, suffix: invoke("candidates", Command.EXPORT_REFERENCES, (keys, suffix))
        )
        self._bind_result_actions(self.accepted_components_workspace, "elements")
        self.candidate_workspace.matchRequested.connect(partial(invoke, "candidates", Command.SEARCH_CANDIDATES))
        self.candidate_workspace.cancelRequested.connect(partial(invoke, "candidates", Command.CANCEL_SEARCH))
        self.plot_control_bar.allObservedBlackChanged.connect(partial(invoke, "plot", Command.ALL_OBSERVED_BLACK))
        self.plot_control_bar.axisCalibrationChanged.connect(self._calibration_indicator_changed)
        bar = self.action_bar
        bar.undoProcessingRequested.connect(partial(invoke, "processing", Command.UNDO_PROCESSING))
        bar.resetProcessingRequested.connect(partial(invoke, "processing", Command.RESET_PROCESSING))
        bar.processingSectionCollapsed.connect(partial(invoke, "processing", Command.CLOSE_SECTION))
        self._section_views = {
            "smooth": (bar.smoothRequested, self._open_smooth_panel),
            "background": (bar.subtractBackgroundRequested, self._open_background_panel),
            "phase_deconvolution": (bar.phaseDeconvolutionRequested, self._open_phase_deconvolution_panel),
            "despike": (bar.despikeRequested, self._open_despike_panel),
            "crop": (bar.cropRequested, self._open_crop_panel),
            "normalize": (bar.normalizeRequested, self._open_normalization_panel),
            "calibration": (bar.axisCalibrationRequested, self._open_axis_calibration_panel),
            "bands": (bar.detectBandsRequested, self._open_band_workspace),
        }
        for key, (signal, _) in self._section_views.items():
            signal.connect(partial(invoke, "processing", Command.OPEN_SECTION, key))

    def _dismiss_selection_menus(self) -> None:
        # These actions capture row IDs or a phase list when the popup opens.
        menus = [self.candidate_workspace._candidate_menu, self.accepted_components_workspace._menu]
        if self._plot_settings_dialog is not None:
            menus.append(self._plot_settings_panel.profile_candidates_workspace._menu)
        for menu in menus:
            menu.close()
            menu.clear()
        self._plot_layer_menu.close()

    def _bind_result_actions(self, results, source):
        invoke = self.desktop_commands.invoke
        results.visibilityChanged.connect(lambda key, show: invoke(source, Command.SET_RESULT_VISIBLE, (key, show)))
        results.colorRequested.connect(partial(invoke, source, Command.RESULT_COLOR))
        results.removeRequested.connect(partial(invoke, source, Command.REMOVE_RESULT))
        results.clearRequested.connect(partial(invoke, source, Command.CLEAR_RESULTS))
        results.exportRequested.connect(lambda keys, suffix: invoke(source, Command.EXPORT_REFERENCES, (keys, suffix)))

    def _bind_editor_actions(self, panel, *, bands=False, phase_output=False):
        editor = ref(panel)
        generation = self.document._generation

        def guarded(callback):
            def deliver(*args):
                current = editor()
                if (current is not None and current is self._active_processing_panel
                        and self.document._generation is generation):
                    callback(*args)
            return deliver

        def bind(signal, command):
            def send(*args):
                value = args if len(args) > 1 else args[0] if args else None
                self.desktop_commands.invoke("processing", command, value)
            signal.connect(guarded(send))

        if bands:
            bind(panel.detectRequested, Command.PREVIEW_PROCESSING)
            bind(panel.applyDetectedRequested, Command.APPLY_PROCESSING)
            bind(panel.addRequested, Command.ADD_BAND)
            bind(panel.deleteRequested, Command.DELETE_BAND)
            bind(panel.editRequested, Command.EDIT_BAND)
            panel.bandSelected.connect(guarded(self.select_band))
            panel.bandsChanged.connect(guarded(self._bands_changed))
            panel.previewInvalidated.connect(guarded(self._clear_numerical_preview))
            return
        if phase_output:
            bind(panel.saveRequested, Command.SAVE_PHASE_OUTPUT)
            bind(panel.exportRequested, Command.EXPORT_FIGURE)
            bind(panel.peakShapeChanged, Command.PEAK_SHAPE)
            panel.layerToggled.connect(guarded(
                lambda key, field, visible: self._set_subtraction_layers((key,), field, visible)
            ))
            panel.backgroundToggled.connect(guarded(
                lambda visible: self._set_plot_layer_visible("subtraction_background_visible", visible)
            ))
            panel.displayChanged.connect(guarded(self._store_phase_display_settings))
        else:
            bind(panel.previewRequested, Command.PREVIEW_PROCESSING)
            bind(panel.applyRequested, Command.APPLY_PROCESSING)
        bind(panel.cancelRequested, Command.CANCEL_PROCESSING)

    def band_editor_active(self, spectrum_id):
        return (self._active_processing_key == "bands"
                and self._active_processing_panel.current_spectrum_id == spectrum_id)

    def render_band_change(self, row, **options):
        self._active_processing_panel.render_band_change(row, **options)

    def _calibration_indicator_changed(self, checked: bool) -> None:
        if not self._syncing_transform_indicators:
            self.desktop_commands.invoke("plot", Command.CALIBRATE_AXIS, checked)

    def _bind_plugin_tools(self, source, items):
        self.desktop_commands.set_tools(source, (key for key, _ in items))
        return partial(self.desktop_commands.invoke, source, Command.PLUGIN_TOOL)

    def request_reference(self) -> None:
        self.source_settings_panel.add_reference()

    def ask_series_name(self, default: str) -> str | None:
        name, accepted = QInputDialog.getText(self, "Add series", "Name:", text=default)
        return name if accepted else None

    def current_tree_object(self):
        return self.project_tree.current_object()

    def ask_new_name(self, current):
        name, accepted = QInputDialog.getText(self, "Rename", "Name:", text=current)
        return name if accepted else None

    def confirm_delete(self, kind, label):
        detail = ("Its spectra will remain under No series." if kind == "series"
                  else "This removes the spectrum and its project metadata.")
        return QMessageBox.question(
            self, tr("Delete project item"), tr("Delete '{label}'?").replace("{label}", label) + "\n\n" + tr(detail),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes

    def refresh_tree_selection(self, kind=None, key=None) -> None:
        self.project_tree_controller._changed(kind, key)

    def set_fullscreen(self, enabled: bool) -> None:
        self._fullscreen_controller.set_fullscreen(enabled)

    def set_context_help(self, enabled: bool) -> None:
        self._context_help.set_enabled(enabled)

    def show_sidebar(self, key: str) -> None:
        self.right_tabs.setCurrentWidget(self._sidebar_tabs[key])

    def show_frontend_settings(self) -> None:
        from .frontend_settings import show_frontend_settings

        show_frontend_settings(self)

    def check_updates(self) -> None:
        from .deferred_updates import update_controller

        update_controller(self).check(manual=True)

    def hide_search_setup(self) -> None:
        self.auto_search_setup.hide()

    def search_unavailable(self, message: str) -> None:
        self.top_toolbar.set_search_mode(self._search_mode)
        self.candidate_workspace.set_unavailable(message)

    def show_processing_section(self, key: str) -> None:
        if key == "calibration":
            self.action_bar.reveal_processing_section(key)
        _, show = self._section_views[key]
        show()
