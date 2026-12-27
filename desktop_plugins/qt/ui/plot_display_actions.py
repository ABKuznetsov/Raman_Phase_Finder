from __future__ import annotations

import json
import math
from dataclasses import replace

import pyqtgraph as pg
from PySide6.QtCore import QPoint, QSettings, QSignalBlocker, Qt
from PySide6.QtGui import QActionGroup, QGuiApplication

from vibrational_finder.core.plot_runtime import SpectrumRuler
from PySide6.QtWidgets import QApplication, QDialog, QInputDialog, QMenu, QVBoxLayout

from vibrational_finder.ui import language as i18n
from vibrational_finder.apps.frontend_processing import PLOT_BAND_ACTIONS
from vibrational_finder.core.models import SignalKind
from vibrational_finder.interface_model.commands import Command
from vibrational_finder.interface_model.plot_appearance import appearance_form_values
from vibrational_finder.interface_model.plot_controls import ASPECT_RATIOS, PLOT_CONTROLS, trace_setting
from vibrational_finder.plot_display_commands import (
    PlotDisplaySettings, apply_plot_display_command, plot_display_settings,
)
from vibrational_finder.plot_export.metadata import CanvasLayer, tag_canvas_item
from vibrational_finder.plot_legends import move_plot_legend
from vibrational_finder.plot_projection import display_spectrum
from vibrational_finder.plot_view_commands import (
    LAYER_FIELDS, apply_plot_view_command, multi_legend_mode, plot_aspect_mode, resolve_plot_view_settings,
    set_subtraction_phase_layers,
)
from vibrational_finder.plugin_api.frontend import DELETE_PLOT_BAND, FrontendCommand
from vibrational_finder.ui.plot_canvas_appearance import apply_spectrum_appearance
from vibrational_finder.plot_appearance_preferences import default_plot_appearance, save_plot_defaults, saved_plot_defaults
from vibrational_finder.plot_settings import PlotViewSettings, is_wavenumber_unit, plot_wavelength_context
from vibrational_finder.ui.app_settings import app_settings
from vibrational_finder.ui.plot_view_settings import PlotViewSettingsWidget


def saved_finder_plot_settings() -> dict:
    if (defaults := saved_plot_defaults()) is not None:
        return defaults
    settings = app_settings()
    key = "plot_view/default_settings/finder"
    raw = settings.value(key, "", type=str) if settings.contains(key) else QSettings(
        "IRRamanPhaseFinder", "Standalone").value(key, "", type=str)
    if not raw:
        return default_plot_appearance()
    try:
        old = json.loads(raw)
        ratio = old.pop("aspect_ratio", None)
        old["aspect_mode"] = "Fit" if ratio is None else next(
            (name for name, aspect in ASPECT_RATIOS.items() if aspect == ratio), "Custom")
        defaults = appearance_form_values({LAYER_FIELDS.get(key, key): value for key, value in old.items()})
    except (ValueError, TypeError, AttributeError, RecursionError):
        return default_plot_appearance()
    try:
        save_plot_defaults(defaults)
    except OSError:
        pass
    return defaults


def _cursor_line(view, line, x, *, anchor=False):
    if x is None:
        if line is not None:
            line.hide()
        return line
    if line is None:
        style = Qt.PenStyle.DotLine if anchor else Qt.PenStyle.SolidLine
        line = pg.InfiniteLine(angle=90, pen=pg.mkPen("#8f969e", style=style))
        tag_canvas_item(line, layer=CanvasLayer.CURSOR, object_id="plot-anchor" if anchor else "plot-cursor",
                        exportable=False)
    if line.scene() is None:
        view.addItem(line, ignoreBounds=True)
    line.setPos(x)
    line.show()
    return line


class PlotDisplayActionsMixin:
    def _init_plot_display_actions(self) -> None:
        controls = self.plot_control_bar
        self._plot_settings_dialog = None
        self._show_candidate_profile = False
        self._plot_cursor = self._plot_anchor = None
        self._ruler = SpectrumRuler()
        self._plot_axis_spectra = ()
        self.spectrum_plot.on_band_edit = self._edit_plot_band
        self.spectrum_plot.on_label_edit = self._store_live_plot_settings
        self.spectrum_plot.scene().sigMouseMoved.connect(self._move_plot_cursor)
        controls.normalizeSpectraChanged.connect(
            lambda enabled: self._apply_plot_display_command(Command.NORMALIZE_DISPLAY, enabled)
        )
        self._sync_all_black_button()
        controls.plotAspectModeChanged.connect(self._set_plot_aspect_mode)
        controls.spectrumDisplayModeChanged.connect(
            lambda mode: self._apply_plot_display_command(Command.DISPLAY_MODE, mode)
        )
        controls.spectrumOffsetPercentChanged.connect(
            lambda percent: self._apply_plot_display_command(Command.DISPLAY_OFFSET, percent)
        )
        self._plot_layer_menu = QMenu(self.spectrum_plot)
        self._phase_legend_menu = i18n.caption(QMenu(self.spectrum_plot), "Phase legend", "setTitle")
        self._phase_legend_menu.setObjectName("phaseLegendMenu")
        self._phase_legend_group = QActionGroup(self._phase_legend_menu)
        self._phase_legend_group.setExclusive(True)
        self._phase_legend_actions = {}
        for code, text in PLOT_CONTROLS.phase_legend_modes:
            action = i18n.caption(self._phase_legend_menu.addAction(text), text)
            action.setData(code)
            action.setCheckable(True)
            self._phase_legend_group.addAction(action)
            self._phase_legend_actions[code] = action
            action.triggered.connect(lambda _checked, mode=code: self._set_multi_legend_mode(mode))
        self.spectrum_plot.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.spectrum_plot.customContextMenuRequested.connect(self._show_plot_layer_menu)
        self.spectrum_plot.secondaryClick.connect(self._show_plot_layer_menu)
        self._sync_plot_display_controls()
        self._apply_plot_aspect()

    def _show_plot_layer_menu(self, point: QPoint) -> None:
        menu = self._plot_layer_menu
        if menu.isVisible():
            return
        # Detach the reusable submenu before clear(), which can delete attached actions.
        menu.removeAction(self._phase_legend_menu.menuAction())
        if old_submenu := getattr(self, "_subtraction_layer_menu", None):
            menu.removeAction(old_submenu.menuAction())
            old_submenu.deleteLater()
            self._subtraction_layer_menu = None
        menu.clear()
        edit = self.spectrum_plot.band_menu_at(point)
        if edit is not None:
            expected = self.spectrum_plot.band_plot
            menu.addAction(i18n.tr(PLOT_BAND_ACTIONS[edit[0]].label),
                           lambda _checked=False: self._edit_plot_band(*edit, expected))
            menu.addSeparator()
        invoke = self.desktop_commands.invoke
        menu.addAction(i18n.tr("Export publication figure…"), lambda: invoke("plot", Command.EXPORT_FIGURE))
        menu.addAction(i18n.tr("Plot settings…"), lambda: invoke("plot", Command.PLOT_SETTINGS))
        menu.addAction(i18n.tr("Show full spectrum"), lambda: invoke("plot", Command.FIT_PLOT))
        menu.addSeparator()
        settings = self.project.ui.plot_view_settings
        multi = self._in_multi_spectra_mode()
        legend = menu.addAction(i18n.tr("Spectrum names"))
        legend.setCheckable(True)
        legend.setChecked(bool(settings.get("legend_visible", True)))
        legend.toggled.connect(lambda visible: self._set_plot_layer_visible("legend_visible", visible))
        phases = menu.addAction(i18n.tr("Phase names"))
        phases.setCheckable(True)
        phases.setChecked(bool(settings.get("phase_names_visible", True)))
        phases.toggled.connect(lambda visible: self._set_plot_layer_visible("phase_names_visible", visible))
        if settings.get("label_offsets"):
            menu.addAction(i18n.tr("Unpin all labels"), lambda: self._store_live_plot_settings({"label_offsets": {}}))
        if multi:
            self._phase_legend_actions[multi_legend_mode(settings)].setChecked(True)
            menu.addMenu(self._phase_legend_menu)
        menu.addSeparator()
        preview = self._preview_result
        reference = (preview.aligned_reference or preview.candidate.reference) if preview is not None else None
        candidate_profile = menu.addAction(i18n.tr("Candidate profile"))
        candidate_profile.setCheckable(True)
        candidate_profile.setEnabled(bool(reference and reference.x and reference.y)
                                     and settings.get("layer_preview_peak_positions_visible", True)
                                     and preview.candidate.key not in self._active_accepted_candidate_keys())
        candidate_profile.setChecked(self._show_candidate_profile)
        i18n.caption(candidate_profile, "Overlay the selected candidate's spectrum without changing its peak lines.", "setToolTip")
        candidate_profile.toggled.connect(lambda visible: invoke("plot", Command.CANDIDATE_PROFILE, visible))
        for label, key, default, tooltip in PLOT_CONTROLS.layer_toggles:
            action = menu.addAction(i18n.tr(label))
            action.setCheckable(True)
            action.setChecked(bool(settings.get(key, default)))
            if tooltip:
                action.setToolTip(i18n.tr(tooltip))
            action.toggled.connect(lambda visible, field=key: self._set_plot_layer_visible(field, visible))
        markers_only = menu.addAction(i18n.tr("Markers only"))
        i18n.caption(markers_only, "Show round phase markers without lines inside peaks or labels. Keep lower reference ticks as set.", "setToolTip")
        markers_only.triggered.connect(lambda: invoke("plot", Command.MARKERS_ONLY))
        self._add_subtraction_layer_menu(menu)
        menu.popup(self.spectrum_plot.viewport().mapToGlobal(point))

    def _edit_plot_band(self, action, target, parameters, expected):
        if expected is not self.spectrum_plot.band_plot:
            return
        command = FrontendCommand(action, self.document.revision, targets=(target,), parameters=parameters)
        try:
            selection = self.band_controller.edit_plot(expected, command, before_focus=self._cancel_previous_spectrum_selection)
        except (OSError, ValueError) as exc:
            self.statusBar().showMessage(i18n.tr(str(exc)), 5000)
            return
        if selection.changed:
            self._refresh_spectrum_selection(selection.spectrum, prepare_gain=False)
        else:
            self._redraw_active_spectrum(preserve_view=True)
        self._reveal_processing_section("bands")
        if self._active_processing_key != "bands":
            self._open_band_workspace()
        self._refresh_band_workspace()
        if action != DELETE_PLOT_BAND:
            self.band_information_card.set_view(self.band_controller.selected_card())
            self.band_information_card.show_anchored()
        elif self.band_controller.selected() is None:
            self.band_information_card.set_view(None)

    def _active_accepted_candidate_keys(self) -> set[str]:
        spectrum = self.active_spectrum()
        profile = self.project.profile_states.get(spectrum.id) if spectrum is not None else None
        return {result.candidate.key for result in profile.selected_results} if profile is not None else set()

    def _set_candidate_profile_visible(self, visible: bool) -> None:
        self._show_candidate_profile = visible
        self._redraw_active_spectrum(preserve_view=True)

    def _add_subtraction_layer_menu(self, menu: QMenu) -> None:
        primary = self.active_spectrum()
        curves = (primary,) + tuple(item for item in self._plot_axis_spectra if primary is None or item.id != primary.id)
        phases = {}
        for spectrum in curves:
            phase_info, bands, _background = self._plotted_subtraction(spectrum)
            for key in dict.fromkeys(band.phase_key for band in bands):
                phases[key or ""] = phase_info.get(key, ("Unassigned / shared bands", "#515661"))[0]
        if not phases:
            return
        menu.addSeparator()
        layers = QMenu(i18n.tr("Phase band layers"), menu)
        self._subtraction_phase_menus = []
        self._subtraction_layer_menu = layers
        menu.addMenu(layers)
        layers.addAction(i18n.tr("Show all components"), lambda: self._set_subtraction_layers(phases, "gaussians", True))
        layers.addAction(i18n.tr("Hide all components"), lambda: self._set_subtraction_layers(phases, "gaussians", False))
        settings = self.project.ui.plot_view_settings
        for name, field, default in self.presentation.spec.phase_display.traces:
            key = trace_setting(field)
            action = layers.addAction(i18n.tr(name))
            action.setCheckable(True)
            action.setChecked(bool(settings.get(key, default)))
            action.toggled.connect(lambda value, field=key: self._set_plot_layer_visible(field, value))
        layers.addSeparator()
        for key, name in phases.items():
            phase_menu = QMenu(name, layers)
            self._subtraction_phase_menus.append(phase_menu)
            layers.addMenu(phase_menu)
            stored = settings.get("subtraction_phase_layers", {}).get(key, {})
            for label, field, default in PLOT_CONTROLS.subtraction_layers:
                if field == "profile" and not key:
                    continue
                action = phase_menu.addAction(i18n.tr(label))
                action.setCheckable(True)
                action.setChecked(bool(stored.get(field, default)))
                action.toggled.connect(
                    lambda value, target=key, prop=field: self._set_subtraction_layers((target,), prop, value)
                )

    def _set_subtraction_layers(self, phase_keys, field: str, visible: bool) -> None:
        if not set_subtraction_phase_layers(self.document, phase_keys, field, visible):
            return
        self.sync_phase_display(field, visible)

    def sync_phase_display(self, field, visible):
        panel = self._active_processing_panel
        if self._active_processing_key == "phase_deconvolution" and panel is not None:
            settings = self.project.ui.plot_view_settings
            panel.sync_layers(settings.get("subtraction_phase_layers", {}))
            panel.sync_traces(settings)
        refit_y = visible and field in {"gaussians", "profile", "experiment", "residual", "background", "visible"}
        self._redraw_active_spectrum(preserve_view=not refit_y, preserve_x_range=refit_y)

    def _show_markers_only(self) -> None:
        if not apply_plot_view_command(self.document, {
            "layer_reference_peak_markers_visible": True,
            "layer_phase_ticks_visible": False,
            "layer_reference_mode_labels_visible": False,
            "layer_reference_assignment_labels_visible": False,
        }):
            return
        self._redraw_active_spectrum(preserve_view=True)
        self._sync_plot_settings_dialog()

    def _set_plot_layer_visible(self, key: str, visible: bool) -> None:
        if not apply_plot_view_command(self.document, {key: visible}):
            return
        if key == "all_observed_black":
            self._sync_all_black_button()
        if (key.startswith("subtraction_") and self._active_processing_key == "phase_deconvolution"
                and self._active_processing_panel is not None):
            self._active_processing_panel.sync_traces(self.project.ui.plot_view_settings)
        self._redraw_active_spectrum(preserve_view=True)
        self._sync_plot_settings_dialog()

    def _sync_all_black_button(self) -> None:
        button = self.plot_control_bar.all_observed_black_button
        blocked = button.blockSignals(True)
        button.setChecked(bool(self.project.ui.plot_view_settings.get("all_observed_black", False)))
        button.blockSignals(blocked)

    def _plot_display_settings(self) -> PlotDisplaySettings:
        return plot_display_settings(self.project.ui)

    def _in_multi_spectra_mode(self) -> bool:
        return self._plot_display_settings().stacked

    def _set_multi_legend_mode(self, mode: str) -> None:
        if apply_plot_view_command(self.document, {"multi_phase_legend_mode": mode}):
            self._redraw_active_spectrum(preserve_view=True)
            self._sync_plot_settings_dialog()

    def _remember_spectrum_legend_position(self, target, x: float, y: float) -> bool:
        return move_plot_legend(self.document, target, x, y)

    def _set_plot_aspect_mode(self, mode: str) -> None:
        if apply_plot_view_command(self.document, {"aspect_mode": mode}):
            self._apply_plot_aspect()

    def _apply_plot_aspect(self) -> None:
        self._sync_plot_aspect(self._plot_settings_model().aspect_ratio)
        self._sync_plot_settings_dialog()

    def _plot_aspect_mode(self) -> str:
        return plot_aspect_mode(self.project.ui.plot_view_settings)

    def _sync_plot_aspect(self, aspect: float | None) -> None:
        bar = self.plot_control_bar.plot_aspect_mode
        mode = self._plot_aspect_mode()
        if bar.currentData() != mode:
            with QSignalBlocker(bar):
                bar.setCurrentIndex(bar.findData(mode))
        self.plot_canvas.set_aspect(aspect)

    def _apply_plot_display_command(self, command: Command, value: str | bool | int) -> None:
        if not apply_plot_display_command(self.document, command, value):
            return
        self._sync_plot_display_controls()
        if command == Command.DISPLAY_MODE:
            if self._active_processing_key not in {None, "bands"}:
                self.cancel_processing_preview()
            self._redraw_active_spectrum()
        elif command == Command.DISPLAY_OFFSET:
            self._update_selected_plot(preserve_x_range=True)
        elif command == Command.NORMALIZE_DISPLAY:
            if self._active_processing_key not in {None, "bands", "phase_deconvolution"}:
                self.cancel_processing_preview()
            self._redraw_active_spectrum(preserve_x_range=True)

    def _display_spectrum(self, spectrum):
        return display_spectrum(spectrum, normalized=self._plot_display_settings().normalized)

    def _sync_plot_display_controls(self) -> None:
        controls = self.plot_control_bar
        settings = self._plot_display_settings()
        # Child widgets can still update their own text and layout during projection.
        with QSignalBlocker(controls):
            controls.spectrum_display_mode.setCurrentText(settings.mode)
            controls.normalize_checkbox.setChecked(settings.normalized)
            controls.offset_slider.setValue(settings.offset_percent)
            controls.offset_value.setText(f"{settings.offset_percent}%")
            controls.offset_slider.setEnabled(settings.stacked)

    def _update_selected_plot(self, *, preserve_x_range: bool = False) -> None:
        if self._in_multi_spectra_mode():
            self._redraw_active_spectrum(preserve_x_range=preserve_x_range)

    def _show_plot_settings(self) -> None:
        if self._plot_settings_dialog is None:
            dialog = QDialog(self)
            dialog.setObjectName("spectroscopyPlotSettings")
            i18n.caption(dialog, "Plot settings", "setWindowTitle")
            dialog.resize(780, 680)
            panel = PlotViewSettingsWidget(self.presentation.spec.plot_appearance, dialog)
            layout = QVBoxLayout(dialog)
            layout.addWidget(panel)
            self._plot_settings_dialog = dialog
            self._plot_settings_panel = panel
            panel.settingsChanged.connect(self._store_live_plot_settings)
            self._bind_result_actions(panel.profile_candidates_workspace, "plot")
        self._sync_plot_settings_dialog(force=True)
        self._refresh_plot_settings_profile()
        self._plot_settings_dialog.show()
        self._plot_settings_dialog.raise_()
        self._plot_settings_dialog.activateWindow()

    def _plot_settings_model(self) -> PlotViewSettings:
        return resolve_plot_view_settings(self.project.ui.plot_view_settings)

    def _sync_plot_settings_dialog(self, *, force: bool = False) -> None:
        dialog = getattr(self, "_plot_settings_dialog", None)
        if dialog is not None and (force or dialog.isVisible()):
            self._plot_settings_panel.set_settings(self.project.ui.plot_view_settings)

    def _store_live_plot_settings(self, changes: dict) -> bool | None:
        stored = self.project.ui.plot_view_settings
        if any(changes.get(key) == "nm" and stored.get(key) != "nm"
               for key in ("bottom_axis_scale", "top_axis_scale")) and self._wavelength_context() is None:
            spectra = self._plot_axis_spectra
            if len(spectra) == 1 and spectra[0].kind == SignalKind.RAMAN and is_wavenumber_unit(spectra[0].x_unit):
                if not self._request_measured_laser():
                    self._sync_plot_settings_dialog(force=True)
                    return False
            else:
                self.statusBar().showMessage(i18n.tr(
                    "Wavelength labels appear when the plotted spectra have compatible measurement settings."), 8000)
        changed = apply_plot_view_command(self.document, changes)
        self._sync_plot_settings_dialog(force=True)
        if not changed:
            return
        self._sync_plot_aspect(self._plot_settings_model().aspect_ratio)
        if self._processing_preview_operation is not None:
            self._apply_plot_appearance()
        else:
            self._redraw_active_spectrum(preserve_view=True)

    def _wavelength_context(self) -> tuple[SignalKind, float] | None:
        return plot_wavelength_context(self._plot_axis_spectra, self.project.sample_metadata)

    def _request_measured_laser(self) -> bool:
        spectra = self._plot_axis_spectra
        if len(spectra) != 1 or spectra[0].kind != SignalKind.RAMAN or not is_wavenumber_unit(spectra[0].x_unit):
            self.statusBar().showMessage(
                i18n.tr("Wavelength needs a spectrum in cm⁻¹. For stacked Raman spectra, set the same laser in Compound details."),
                8000,
            )
            return False
        spectrum = spectra[0]
        document = self.document
        generation, revision = document._generation, document.revision
        focus = document.state.active_spectrum_key
        laser, accepted = QInputDialog.getDouble(
            QApplication.activeModalWidget() or self._plot_settings_dialog or self, i18n.tr("Raman excitation"),
            i18n.tr("Laser wavelength (nm)"), 0.0, 0.0, 100000.0, 3,
        )
        # A pending open can finish inside the native dialog's nested event loop.
        if (self.document is not document or document._generation is not generation
                or document.revision != revision or document.state.active_spectrum_key != focus
                or len(self._plot_axis_spectra) != 1 or self._plot_axis_spectra[0].id != spectrum.id):
            return False
        if not accepted or not math.isfinite(laser) or laser <= 0.0:
            if accepted:
                self.statusBar().showMessage(i18n.tr("Enter a positive laser wavelength to use nm."), 5000)
            return False
        from vibrational_finder.interface_model.measurement import edit_measurement

        edit_measurement(document, spectrum.id, {"laser_nm": f"{laser:g}"})
        metadata = self.project.sample_metadata[spectrum.id]
        active = self.active_spectrum()
        if active is not None and active.id == spectrum.id:
            self.sample_metadata_panel.set_metadata(
                {**self.sample_metadata_panel.metadata(), **metadata}, spectrum_name=spectrum.name,
            )
        return True

    def _refresh_plot_settings_profile(self) -> None:
        panel = getattr(self, "_plot_settings_panel", None)
        if panel is None:
            return
        spectrum = self.active_spectrum()
        panel.set_active_profile_label((spectrum.name or spectrum.id) if spectrum else "",
                                       comparison=bool(self.project.working_references))
        if spectrum is None:
            panel.profile_candidates_workspace.set_components(
                self.project.working_references, self.project.visible_working_reference_keys,
                self.project.candidate_colors, scored=False,
            )
            return
        profile = self.project.profile_states.get(spectrum.id) if spectrum else None
        panel.profile_candidates_workspace.set_components(
            profile.selected_results if profile else [],
            profile.visible_selected_candidate_keys if profile else set(),
            self.project.candidate_colors,
        )

    def _move_plot_cursor(self, position) -> None:
        view = self.spectrum_plot.getViewBox()
        spectrum = self.active_spectrum()
        if not (spectrum is not None or self.project.visible_working_reference_keys) or not (
            view.sceneBoundingRect().contains(position)
        ):
            for line in (self._plot_cursor, self._plot_anchor):
                if line is not None:
                    line.hide()
            self._ruler.reset()
            self.plot_control_bar.set_cursor_readout()
            return
        point = view.mapSceneToView(position)
        axis = self.spectrum_plot.getAxis("bottom")
        source = None
        if spectrum is not None and QGuiApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier:
            for item in self.spectrum_plot.listDataItems():
                if (item.isVisible() and getattr(item, "_vibrational_owner_id", None) == spectrum.id
                        and getattr(item, "_vibrational_layer", None) in
                        (CanvasLayer.OBSERVED.value, CanvasLayer.PROCESSED.value)):
                    source = getattr(item, "_raman_series", None)
                    if source is not None:
                        break
        reading = self._ruler.read(source, view.viewRange()[0], point.x(), axis.wavelength_context)
        raw, intensity, delta = reading or (point.x(), point.y(), "")
        x = float(axis.display_values([raw])[0])
        self.plot_control_bar.set_cursor_readout(
            position=x if math.isfinite(x) else None, intensity=intensity, delta=delta,
            kind=spectrum.kind if spectrum is not None else SignalKind.RAMAN,
            x_unit="nm" if axis.wavelength_context is not None else "cm⁻¹",
        )
        show = reading or self.project.ui.plot_view_settings.get("cursor_vertical_line_visible", False)
        self._plot_cursor = _cursor_line(view, self._plot_cursor, raw if show else None)
        self._plot_anchor = _cursor_line(view, self._plot_anchor, self._ruler.start, anchor=True)

    def _apply_plot_appearance(self, *, spectrum=None) -> None:
        settings = self._plot_settings_model()
        calibrating = getattr(self, "_calibration_proposal", None) is not None
        if calibrating:
            settings = replace(settings, layer_total_profile_visible=True)
        self._sync_plot_aspect(settings.aspect_ratio)
        if spectrum is None and getattr(self.spectrum_plot, "_vibrational_spectrum_id", None):
            spectrum = self.active_spectrum()
        reference_comparison = spectrum is None and self.active_spectrum() is None and bool(self.project.working_references)
        relative = not calibrating and (reference_comparison or self._plot_display_settings().normalized)
        apply_spectrum_appearance(
            self.spectrum_plot, settings,
            title=spectrum.name if spectrum else i18n.tr("Raman Phase Finder: spectrum and candidate markers"),
            x_label=i18n.tr("Raman shift" if reference_comparison or (
                spectrum is not None and spectrum.kind == SignalKind.RAMAN
            ) else "Wavenumber"),
            y_label=i18n.tr("Relative intensity" if relative else "Intensity"),
            y_unit="" if relative else spectrum.y_unit if spectrum else "a.u.",
            x_unit=spectrum.x_unit if spectrum else "cm⁻¹",
            all_black=bool(self.project.ui.plot_view_settings.get("all_observed_black", False)),
            wavelength_context=(plot_wavelength_context((spectrum,), self.project.sample_metadata)
                                if calibrating and spectrum is not None else self._wavelength_context()),
        )
        if not settings.cursor_vertical_line_visible and self._plot_cursor is not None:
            self._plot_cursor.hide()
