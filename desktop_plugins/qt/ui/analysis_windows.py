from __future__ import annotations

from dataclasses import replace

import numpy as np

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCloseEvent, QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QScrollArea,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from vibrational_finder.ui import language as i18n
from vibrational_finder.apps.interface_settings import read_scale
from vibrational_finder.ui.language import caption
from vibrational_finder.core.models import SignalKind
from vibrational_finder.band_controller import band_target
from vibrational_finder.band_plot import measured_band_options, project_measured_bands
from vibrational_finder.interface_model.commands import Command
from vibrational_finder.interface_model.presentation import DesktopPresentation
from vibrational_finder.interface_model.reference_browsing import reference_card_text
from vibrational_finder.interface_model.elements import ElementFilter
from vibrational_finder.interface_model.panels import ACCEPTED, CANDIDATES
from vibrational_finder.metadata import APP_NAME
from vibrational_finder.models import ObservedSpectrum
from vibrational_finder.plugin_api.background import BASELINE_SLOT
from vibrational_finder.plugin_api.processing import BAND_DETECTION_SLOT, SMOOTHING_SLOT
from vibrational_finder.project_document import ProjectDocument
from vibrational_finder.project_model import observed_by_id, observed_spectra
from vibrational_finder.project_state import VibrationalProjectState
from vibrational_finder.project_tree_commands import select_spectrum
from vibrational_finder.raman_product import require_raman_project
from vibrational_finder.ui.finder_action_bar import FinderActionBar
from vibrational_finder.ui.finder_plot_control_bar import FinderPlotControlBar
from vibrational_finder.ui.finder_top_toolbar import FinderTopToolbar
from vibrational_finder.ui.observed_spectrum_actions import ObservedSpectrumActionsMixin
from vibrational_finder.ui.plot_display_actions import PlotDisplayActionsMixin
from vibrational_finder.ui.project_tree import ProjectTree
from vibrational_finder.ui.project_controls import ProjectControlsWidget
from vibrational_finder.ui.composition_panel import SpectroscopyCompositionPanel
from vibrational_finder.ui.project_document_actions import ProjectDocumentActionsMixin
from vibrational_finder.ui.project_tree_controller import ProjectTreeController
from vibrational_finder.ui.sample_metadata_panel import SampleMetadataPanel
from vibrational_finder.ui.band_information_card import BandInformationCard
from vibrational_finder.ui.background_task import BackgroundTaskLane
from vibrational_finder.ui.spectrum_processing_actions import SpectrumProcessingActionsMixin
from vibrational_finder.ui.plugin_analysis_preview import PluginAnalysisPreviewMixin
from vibrational_finder.ui.plugin_match_actions import PluginMatchActionsMixin
from vibrational_finder.ui.plugin_presentation_actions import PluginPresentationActionsMixin
from vibrational_finder.ui.system_theme import SystemThemeObserver
from vibrational_finder.ui.theme import is_dark_theme, window_style
from vibrational_finder.ui.vibrational_plot import (
    SpectrumPlotCanvas, create_vibrational_plot_widget, layout_band_annotations, show_observed_spectrum,
    show_reference_layers, show_subtraction_experiment, show_subtraction_layers,
    show_catalog_preview,
)
from vibrational_finder.plot_legends import reference_legend_entries, subtraction_legend_entries
from vibrational_finder.ui.spectrum_legends import show_spectrum_legends
from vibrational_finder.ui.workspace_preferences import WorkspacePreferences, WorkspaceState
from vibrational_finder.ui.layout_state import SplitterLayoutState, normalize_splitter_ratios
from vibrational_finder.services.spectroscopy_source_catalog import SpectroscopySourceCatalog
from vibrational_finder.ui.source_settings_panel import SourceSettingsPanel
from vibrational_finder.ui.candidate_workspace import CandidateWorkspace
from vibrational_finder.ui.analysis_actions import SpectroscopyAnalysisActionsMixin
from vibrational_finder.ui.accepted_components_workspace import AcceptedComponentsWorkspace
from vibrational_finder.ui.publication_export_actions import PublicationExportActionsMixin
from vibrational_finder.ui.interface_scaling import INTERFACE_SCALE_PERCENTAGES, interface_density_factor
from vibrational_finder.ui.ui_density import UiDensity
from vibrational_finder.desktop_controller import DesktopCommands
from vibrational_finder.ui.desktop_bindings import DesktopBindingsMixin


class AnalysisTabs(QTabWidget):
    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Keep the actual page titles and native keyboard navigation.
        bar = self.tabBar()
        compact = self.width() < 350
        if bar.property("compactTitles") != compact:
            bar.setProperty("compactTitles", compact)
            bar.setStyleSheet("QTabBar#analysisTabBar { font-size: 11px; } "
                              "QTabBar#analysisTabBar::tab { padding: 8px 3px; }"
                              if compact else "")


class SpectroscopyFinderWindow(
    DesktopBindingsMixin,
    PublicationExportActionsMixin,
    PluginAnalysisPreviewMixin,
    PluginPresentationActionsMixin,
    PluginMatchActionsMixin,
    SpectroscopyAnalysisActionsMixin,
    SpectrumProcessingActionsMixin,
    ProjectDocumentActionsMixin,
    ObservedSpectrumActionsMixin,
    PlotDisplayActionsMixin,
    QMainWindow,
):
    """Main Raman Phase Finder workspace."""

    def __init__(
        self,
        project: VibrationalProjectState | None = None,
        *,
        defer_initial_plot: bool = False,
        defer_source_settings: bool = False,
        workspace_preferences: WorkspacePreferences | None = None,
        source_catalog: SpectroscopySourceCatalog | None = None,
    ) -> None:
        super().__init__()
        self._application_ref = QApplication.instance()
        initial_project = project or VibrationalProjectState()
        require_raman_project(initial_project)
        self.document = ProjectDocument(initial_project)
        self.desktop_commands = DesktopCommands(self.document, self)
        workbench = self.document.workbench
        self.project = self.document.state
        self.source_catalog = source_catalog or SpectroscopySourceCatalog(self.project.ui, project=self.project)
        self.last_import_failures: list[str] = []
        self.workspace_preferences = workspace_preferences or WorkspacePreferences()
        restored_workspace = self.workspace_preferences.load()
        self._layout_state = SplitterLayoutState(self.workspace_preferences.settings)
        self.ui_density_factor = 1.0
        self._ui_scale_percent = restored_workspace.ui_scale_percent
        self._density = UiDensity()
        self.interface_scale = read_scale()
        self._interface_scaling = False
        self._applied_density: float | None = None
        self._interface_scale_timer = QTimer(self)
        self._interface_scale_timer.setSingleShot(True)
        self._interface_scale_timer.timeout.connect(self._update_interface_scaling)
        self._dark_theme = is_dark_theme(self)
        self.setObjectName("spectroscopyFinderWindow")
        self.setWindowTitle(APP_NAME)
        self.resize(1440, 900)
        self.setStyleSheet(window_style(self._dark_theme))

        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(8, 6, 8, 4)
        root.setSpacing(6)
        def invoke(source, command):
            value = True if command is Command.EDIT_LAYOUT else None
            self.desktop_commands.invoke(source, command, value)

        self.presentation = DesktopPresentation(
            workbench.interface, invoke, enabled=lambda key: self.top_toolbar.command_enabled(key),
        )
        self.top_toolbar = FinderTopToolbar(presentation=self.presentation)
        root.addWidget(self.top_toolbar)

        self.sidebar = QWidget()
        self.sidebar.setObjectName("projectSidebar")
        self.sidebar.setMinimumWidth(170)
        sidebar_layout = QVBoxLayout(self.sidebar)
        sidebar_layout.setContentsMargins(0, 0, 0, 0)
        sidebar_layout.setSpacing(6)
        self.project_controls = ProjectControlsWidget()
        sidebar_layout.addWidget(self.project_controls)
        self.project_tree = ProjectTree()
        self.project_tree.setObjectName("projectTree")
        from .project_notes import ProjectNotes
        self.project_notes = ProjectNotes(self.project_tree, self.document)
        sidebar_layout.addWidget(self.project_notes, 1)
        self.add_series_button = self.project_controls.add_series_button
        self.move_up_button = self.project_controls.move_up_button
        self.move_down_button = self.project_controls.move_down_button

        self.center = QWidget()
        center_layout = QVBoxLayout(self.center)
        center_layout.setContentsMargins(0, 0, 0, 0)
        center_layout.setSpacing(6)
        self.plot_host = QWidget()
        plot_layout = QVBoxLayout(self.plot_host)
        plot_layout.setContentsMargins(0, 0, 0, 0)
        plot_layout.setSpacing(6)
        self.plot_control_bar = FinderPlotControlBar()
        self.spectrum_plot = create_vibrational_plot_widget()
        self.spectrum_plot.setObjectName("spectrumPlot")
        self.plot_canvas = SpectrumPlotCanvas(self.spectrum_plot)
        plot_layout.addWidget(self.plot_canvas, 1)
        plot_layout.addWidget(self.plot_control_bar)
        self.band_information_card = BandInformationCard(self.plot_host)
        self.center_splitter = QSplitter(Qt.Orientation.Vertical)
        self.center_splitter.setObjectName("centerSplitter")
        self._layout_state.register("center_splitter", self.center_splitter)
        self.candidate_workspace = CandidateWorkspace(table_spec=self.presentation.tables[CANDIDATES.id])
        self.candidate_workspace.status_label.messagePublished.connect(self.statusBar().showMessage)
        self.candidate_workspace.table.horizontalHeader().setSectionsMovable(True)
        self._layout_state.register_table(CANDIDATES.id, self.candidate_workspace.table)
        self.candidate_workspace.search_controls.hide()
        self.candidate_panel = self.candidate_workspace
        from .map_dialog import MapTabs
        self.map_tabs = MapTabs(self, self.plot_host)
        center_panes = {"plot": self.map_tabs, "candidates": self.candidate_panel}
        center_layout_spec = self.presentation.splits["spectra"]
        for pane_id in center_layout_spec.pane_ids:
            self.center_splitter.addWidget(center_panes[pane_id])
        for index, stretch in enumerate(center_layout_spec.stretch):
            self.center_splitter.setStretchFactor(index, stretch)
        self.center_splitter.setSizes(list(center_layout_spec.initial_sizes))
        center_layout.addWidget(self.center_splitter, 1)

        self.accepted_components_workspace = AcceptedComponentsWorkspace(table_spec=self.presentation.tables[ACCEPTED.id])
        self.accepted_components_workspace.table.horizontalHeader().setSectionsMovable(True)
        self._layout_state.register_table(ACCEPTED.id, self.accepted_components_workspace.table)
        self.accepted_components_panel = self.accepted_components_workspace
        self.composition_panel = SpectroscopyCompositionPanel(self.accepted_components_workspace)
        self._layout_state.register("composition_splitter", self.composition_panel.splitter)
        self.element_states: dict[str, str] = {}
        self.selected_element_order: list[str] = []
        self.exclude_all_other_elements = False
        self.document.set_analysis_mode("search")
        self._restore_composition_filter_from_project()
        self.action_bar = FinderActionBar(interface=self.presentation.spec)
        self.sample_metadata_panel = SampleMetadataPanel()
        self.compound_details_panel = QWidget()
        details_layout = QVBoxLayout(self.compound_details_panel)
        details_layout.setContentsMargins(6, 6, 6, 6)
        details_layout.addWidget(self.sample_metadata_panel)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setObjectName("processingScroll")
        scroll.viewport().setObjectName("processingViewport")
        scroll.viewport().setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.reference_card_details = QLabel(reference_card_text(None))
        self.reference_card_details.setObjectName("referenceCardDetails")
        self.reference_card_details.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.reference_card_details.setWordWrap(True)
        self.reference_card_details.setTextFormat(Qt.TextFormat.PlainText)
        self.reference_card_details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        scroll.setWidget(self.reference_card_details)
        details_layout.addWidget(scroll, 1)

        self.right_tabs = AnalysisTabs()
        self.right_tabs.setObjectName("analysisSidebar")
        self.right_tabs.setMinimumWidth(280)
        self.right_tabs.tabBar().setObjectName("analysisTabBar")
        self.right_tabs.setElideMode(Qt.TextElideMode.ElideRight)
        self._sidebar_tabs = {"elements": self.composition_panel, "processing": self.action_bar,
                        "details": self.compound_details_panel}
        for tab in self.presentation.tabs:
            index = self.right_tabs.addTab(self._sidebar_tabs[tab.id], tab.label)
            caption(self.right_tabs, "Phase" if tab.id == "details" else tab.label_key, "setTabText", index)
            caption(self.right_tabs, tab.label_key, "setTabToolTip", index)
        self.analysis_tabs = self.right_tabs

        self._background_lane = BackgroundTaskLane()
        self.source_settings_panel = SourceSettingsPanel(
            self.source_catalog, settings=self.workspace_preferences.settings, defer_refresh=defer_source_settings,
            reference_lane=self._background_lane, document=self.document,
        )
        self.source_settings_dialog = QDialog(self)
        self.source_settings_dialog.setObjectName("sourceSettingsDialog")
        i18n.caption(self.source_settings_dialog, "Spectroscopy databases", "setWindowTitle")
        self.source_settings_dialog.setModal(False)
        source_dialog_layout = QVBoxLayout(self.source_settings_dialog)
        source_dialog_layout.setContentsMargins(8, 8, 8, 8)
        source_dialog_layout.addWidget(self.source_settings_panel)
        self.source_settings_dialog.resize(920, 650)
        self.main_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.main_splitter.setObjectName("workspaceSplitter")
        self._layout_state.register("main_splitter", self.main_splitter)
        main_panes = {"project": self.sidebar, "spectra": self.center, "analysis": self.right_tabs}
        main_layout_spec = self.presentation.splits["workspace"]
        for pane_id in main_layout_spec.pane_ids:
            self.main_splitter.addWidget(main_panes[pane_id])
        for index, stretch in enumerate(main_layout_spec.stretch):
            self.main_splitter.setStretchFactor(index, stretch)
        self.main_splitter.setHandleWidth(8)
        self.main_splitter.setSizes(list(main_layout_spec.initial_sizes))
        self.workspace_splitter = self.main_splitter
        root.addWidget(self.main_splitter, 1)
        self.setCentralWidget(central)
        self._layout_state.add_pin_corner(self.right_tabs, None)
        self.top_toolbar.attach_layout_controls(
            self._layout_state.pin_button,
            self._layout_state.help_button,
        )
        self._layout_state.restore()
        for name, splitter in self._layout_state._splitters.items():
            splitter.splitterMoved.connect(
                lambda _position, _index, key=name, target=splitter: self._remember_splitter_ratio(key, target)
            )

        self.project_tree_controller = ProjectTreeController(self)
        self.project_tree.active_spectrum_requested.connect(lambda _: self.map_tabs.setCurrentIndex(0))
        self.project_tree.active_spectrum_requested.connect(self.set_active_spectrum)
        self.project_tree.spectrum_visibility_requested.connect(self.project_tree_controller.set_visibility)
        self.project_tree.result_requested.connect(lambda ref: self._show_scientific_results(ref, read_only=True))
        self.project_tree.map_requested.connect(self.request_raman_maps)
        self.project_tree.project_selected.connect(self._show_working_references)
        self.sample_metadata_panel.metadataEdited.connect(self._sample_metadata_edited)
        self.composition_panel.searchRequested.connect(self._search_candidates_in_current_mode)
        self.composition_panel.query_edit.textChanged.connect(self.candidate_workspace.query_edit.setText)
        self._init_project_file_actions()
        self._init_spectrum_import_actions()
        self._init_spectrum_processing_actions()
        self._init_plot_display_actions()
        self._init_analysis_actions()
        self._init_plugin_match_actions()
        self._init_publication_export_actions()
        self._init_plugin_presentation()
        self._init_plugin_analysis_preview()
        self._build_menu_bar()
        self._refresh_plugin_tools()
        self._plugin_analysis_menu_state()
        from vibrational_finder.ui.context_help import ContextHelpController

        self._context_help = ContextHelpController(self)
        self._bind_desktop_commands()
        self.restore_workspace_state(restored_workspace)
        self._update_interface_scaling()
        self._set_search_mode("search")
        self._refresh_project_tree()
        initial = self.project.active_spectrum_key
        if initial is None:
            ordered = self._ordered_spectra()
            initial = ordered[0].id if ordered else None
        if not defer_initial_plot:
            self.set_active_spectrum(initial)
        self.apply_native_theme(self._dark_theme)
        self._theme_observer = SystemThemeObserver(self)
        self._theme_observer.changed.connect(lambda dark, _previous: self.apply_native_theme(dark))
        i18n.watch(self, "desktop-language", lambda obj: obj._refresh_language(), initial=False)

    def _refresh_language(self):
        self._apply_plot_appearance()
        if self._plugin_plot_layers is not None:
            self._plugin_plot_layers.update_labels()
        if self.statusBar().currentMessage() == getattr(self, "_plugin_completion_notice", None):
            self.statusBar().clearMessage()

    @staticmethod
    def _placeholder(text: str, object_name: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName(object_name)
        label.setWordWrap(True)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setEnabled(False)
        return label

    def _ordered_spectra(self) -> list[ObservedSpectrum]:
        return observed_spectra(self.project)

    def _build_menu_bar(self) -> None:
        from vibrational_finder.plugin_api.data import EXPORT_FORMAT_SLOT
        from vibrational_finder.plugin_host.data_formats import list_data_formats
        from vibrational_finder.ui.finder_menu import add_plugin_data_export_action, build_finder_menu_bar

        build_finder_menu_bar(self)
        if list_data_formats(EXPORT_FORMAT_SLOT):
            add_plugin_data_export_action(self)

    def _refresh_plugin_tools(self) -> None:
        from vibrational_finder.ui.finder_menu import set_plugin_menu_actions, set_plugin_workspaces_available

        tools = self._ensure_background_releases().placed_tools()
        self._plugin_tools = {tool.id: tool for tool in tools}
        presentation = self._presentation_items()

        def bind(source, placement):
            numerical = tuple((tool.id, tool.label) for tool in tools if tool.placement == placement)
            items = (*numerical, *presentation[placement])
            return items, self._bind_plugin_tools(source, items)

        self.top_toolbar.set_plugin_toolbar_actions(*bind("toolbar", "toolbar.search"))
        set_plugin_menu_actions(self, *bind("menu.plugins", "menu.plugins"))
        self.action_bar.set_plugin_panel_actions(*bind("processing", "sidebar.processing"))
        set_plugin_workspaces_available(self, bool(self._presentation.workspaces()))

    def _invoke_plugin_tool(self, tool_id: str) -> None:
        tool = self._plugin_tools.get(tool_id)
        if tool is None:
            self._invoke_presentation_tool(tool_id)
            return
        try:
            spec = self._ensure_background_releases().require_tool(tool)
        except (OSError, ValueError, RecursionError):
            self.statusBar().showMessage(i18n.tr("This plugin tool is no longer available here."), 5000)
            self._refresh_plugin_tools()
            return
        if self.active_spectrum() is None:
            self.statusBar().showMessage(i18n.tr("Select a spectrum to use this tool."), 5000)
            return
        activate = {
            BASELINE_SLOT: self._open_background_panel,
            SMOOTHING_SLOT: self._open_smooth_panel,
            BAND_DETECTION_SLOT: self._open_band_workspace,
        }.get(spec.slot)
        if activate is not None:
            activate(tool.method)

    def _show_help(self) -> None:
        QMessageBox.information(
            self,
            APP_NAME,
            "Import Raman spectra, process the signal, select chemical filters, "
            "identify compounds, and export a publication-ready figure.",
        )

    def _refresh_project_tree(self) -> None:
        self.project_tree.set_project(
            project_id=self.project.project_id,
            project_name=self.project.project_name,
            spectra=self._ordered_spectra(),
            series=self.project.series,
            spectrum_order_ids=self.project.spectrum_order_ids,
            visible_spectrum_ids=self.project.visible_observed_keys,
            maps=self.project.maps, artifacts=self.project.artifacts,
        )
        self.project_notes.rebuilt()
        self.map_tabs.sync()

    def active_spectrum(self) -> ObservedSpectrum | None:
        return self.document.active_spectrum()

    def _show_plugin_manager(self, *, browse=False) -> None:
        from vibrational_finder.core.app_paths import app_data_root
        from vibrational_finder.plugins import plugin_session
        from vibrational_finder.plugins.package_store import (
            PluginStore, REFRESH_BACKGROUND_METHODS, REFRESH_PEAK_SHAPES, REFRESH_PROCESSING_METHODS,
            REFRESH_REFERENCE_SOURCES,
        )
        from vibrational_finder.ui.phase_deconvolution_panel import PhaseDeconvolutionPanel
        from vibrational_finder.ui.plugin_manager_dialog import PluginManagerDialog

        if (dialog := getattr(self, "_plugin_manager_dialog", None)) is not None:
            if browse:
                dialog._check_online()
            dialog.exec()
            self._refresh_project_plugin_notice()
            return

        registry, issues = plugin_session()

        def validate_activation(action, plugin_id, candidate):
            if action == REFRESH_REFERENCE_SOURCES:
                self.source_catalog.refresh_plugin_sources(candidate, plugin_id, validate_only=True)

        def refresh_activation(action, plugin_id):
            if action == REFRESH_PEAK_SHAPES:
                panel = self.action_bar.section_editor("phase_deconvolution")
                if isinstance(panel, PhaseDeconvolutionPanel):
                    panel.refresh_peak_shapes()
            elif action == REFRESH_REFERENCE_SOURCES:
                affected = self.source_catalog.refresh_plugin_sources(registry, plugin_id)
                self.source_settings_panel.refresh_activated_sources(affected)
                self._analysis_sources_changed()
            elif action == "match_ranker":
                self.auto_search_setup.refresh_match_rankers()
            elif action in (REFRESH_BACKGROUND_METHODS, REFRESH_PROCESSING_METHODS):
                self.refresh_numerical_methods()
                self._refresh_plugin_tools()
            self._refresh_project_plugin_notice()

        dialog = PluginManagerDialog(
            PluginStore(app_data_root() / "plugins"), self, registry=registry, issues=issues,
            when_idle=self._background_lane.when_idle, validate_activation=validate_activation,
            background_releases=self._ensure_background_releases(), background_lane=self._background_lane,
        )
        self._plugin_manager_dialog = dialog
        dialog.pluginChanged.connect(refresh_activation)
        dialog.presentationPermissionsChanged.connect(self._refresh_presentation_permissions)
        dialog.analysisPermissionsChanged.connect(self._refresh_analysis_preview_permissions)
        if browse:
            dialog._check_online()
        dialog.exec()
        self._refresh_project_plugin_notice()

    def _show_working_references(self) -> None:
        if self.project.working_references and self.active_spectrum() is not None:
            self._set_search_mode("search", redraw=False)
            self.set_active_spectrum(None)

    def set_active_spectrum(self, spectrum_id: str | None, *, prepare_gain: bool = True) -> None:
        try:
            selection = select_spectrum(
                self.document, spectrum_id, before_change=self._cancel_previous_spectrum_selection,
            )
        except (OSError, ValueError) as exc:
            active = self.document.active_spectrum()
            if active is not None:
                blocked = self.project_tree.blockSignals(True)
                try:
                    self.project_tree.select_object("spectrum", active.id)
                finally:
                    self.project_tree.blockSignals(blocked)
            QMessageBox.warning(self, i18n.tr("Open project"), i18n.tr(str(exc)))
            return
        if selection is None:
            return
        self._refresh_spectrum_selection(self.document.active_spectrum("analysis"), prepare_gain=prepare_gain)

    def _cancel_previous_spectrum_selection(self) -> None:
        self._dismiss_selection_menus()
        if hasattr(self, "_plugin_native_plot"):
            self._cancel_presentation_selection()
        if hasattr(self, "plugin_match_job_controller"):
            self.plugin_match_job_controller.cancel()
        if hasattr(self, "_preview_result"):
            self._cancel_reference_browse()
            self._cancel_reference_jobs()
            self._preview_result = None
        if hasattr(self, "processing_controller") and self._active_processing_key != "bands":
            self.cancel_processing_preview()

    def _refresh_spectrum_selection(self, spectrum: ObservedSpectrum | None, *, prepare_gain: bool) -> None:
        # All panes read the selection committed to this project's document.
        if hasattr(self, "_analysis_preview_dispatcher"):
            self._sync_plugin_analysis_selection()
        if spectrum is not None:
            blocked = self.project_tree.blockSignals(True)
            self.project_tree.select_object("spectrum", spectrum.id)
            self.project_tree.blockSignals(blocked)
            from vibrational_finder.interface_model.measurement import measurement_view

            self.sample_metadata_panel.set_measurement(measurement_view(self.project, spectrum))
        elif hasattr(self, "sample_metadata_panel"):
            self.sample_metadata_panel.clear()
        if self.band_controller.selected() is None:
            self.band_information_card.set_view(None)
        self._redraw_active_spectrum()
        if hasattr(self, "processing_controller"):
            self._refresh_processing_controls()
            self._refresh_band_workspace()
        if hasattr(self, "candidate_workspace"):
            self._refresh_candidate_workspace(prepare_gain=prepare_gain)
            self._refresh_accepted_components_workspace()

    def _redraw_active_spectrum(self, *, preserve_view: bool = False, preserve_x_range: bool = False) -> None:
        from vibrational_finder.apps.accepted_phases import hidden_accepted_phases
        from vibrational_finder.plot_projection import project_spectra_for_display

        if self.band_information_card.isVisible():
            self.band_information_card.set_view(self.band_controller.selected_card())
        if self._redraw_axis_calibration_preview(preserve_view=preserve_view, preserve_x_range=preserve_x_range):
            self._redraw_plugin_layers(False)
            return
        if self._redraw_native_background_preview(preserve_view=preserve_view, preserve_x_range=preserve_x_range):
            self._redraw_plugin_layers(False)
            return
        if self._redraw_smoothing_preview(preserve_view=preserve_view, preserve_x_range=preserve_x_range):
            self._redraw_plugin_layers(False)
            return
        previous = self.spectrum_plot.viewRange() if preserve_view or preserve_x_range else None
        spectrum = self.document.active_spectrum("plot")
        detected = self._band_detection_preview()
        subtraction = getattr(self, "_phase_subtraction_preview", None) if spectrum is not None else None
        if subtraction is not None:
            derived = replace(spectrum, x=list(subtraction.x), y=list(subtraction.corrected))
            primary, overlays = self._display_spectrum(derived), ()
        else:
            primary, overlays = project_spectra_for_display(self.project, spectrum, reveal_active=detected is not None)
        active_visible = spectrum is not None and primary is not None and primary.id == spectrum.id
        displayed = ((primary, 0.0), *overlays) if primary is not None else ()
        axis_spectra = tuple(observed for observed, _ in displayed)
        axes_changed = tuple(item.id for item in axis_spectra) != tuple(item.id for item in self._plot_axis_spectra)
        self._plot_axis_spectra = axis_spectra
        settings = self.project.ui.plot_view_settings
        from vibrational_finder.plot_view_commands import reference_plot_options

        reference_options = reference_plot_options(settings)
        band_plot = None
        if subtraction is None:
            traces = ((trace.id, trace.x, trace.y, offset) for trace, offset in displayed)
            if detected is not None:
                band_plot = detected.plot(traces, settings, plot_node=self.document.workbench.plot_node)
            else:
                band_plot = project_measured_bands(
                    traces, self.project.sample_bands, selected=self.band_controller.selected(),
                    plot_node=self.document.workbench.plot_node,
                    editable_spectrum_id=spectrum.id if spectrum is not None else None,
                    **measured_band_options(settings, inspect=self._search_mode == "bands"),
                )
        show_observed_spectrum(
            self.spectrum_plot,
            primary,
            defer_navigation=True,
            preview=subtraction is not None,
            band_plot=band_plot,
            on_band_selected=self.select_band if band_plot and band_plot.markers and not band_plot.preview else None,
            preserve_view=preserve_view,
            preserve_x_range=preserve_x_range,
            overlays=overlays,
            all_observed_black=bool(settings.get("all_observed_black", False)),
        )
        preview = getattr(self, "_preview_result", None)
        if not settings.get("layer_preview_peak_positions_visible", True):
            preview = None
        if primary is not None and preview is not None and preview.candidate.kind not in {
            primary.kind, SignalKind.UNKNOWN,
        }:
            preview = None
        phases_by_spectrum = {}
        working_legend = []
        normalized = self._plot_display_settings().normalized
        originals = observed_by_id(self.project) if normalized and subtraction is None else {}
        for observed, offset in displayed or ((None, 0.0),):
            phase_info, subtraction_bands, background = self._plotted_subtraction(observed)
            if observed is not None and (subtraction_bands or background is not None or subtraction is not None):
                normalization = (0.0, 1.0)
                if normalized:
                    raw = np.asarray(
                        subtraction.corrected if subtraction is not None else originals.get(observed.id, observed).y,
                        dtype=float,
                    )
                    finite = raw[np.isfinite(raw)]
                    if finite.size:
                        normalization = (float(finite.min()), 1 / (float(np.ptp(finite)) or 1.0))
                experiment_visible = subtraction is not None and settings.get("subtraction_experiment_visible", False)
                residual_visible = subtraction is None or settings.get("subtraction_residual_visible", True)
                drawn_samples = show_subtraction_layers(
                    self.spectrum_plot, observed, phase_info, subtraction_bands, settings, offset=offset,
                    normalization=normalization, exportable=True, background=background,
                    experiment=(subtraction.x, subtraction.measured) if experiment_visible else None,
                    residual_visible=residual_visible,
                    hidden_phases=hidden_accepted_phases(self.project.profile_states.get(observed.id))
                    if subtraction is not None else frozenset(),
                )
                show_subtraction_experiment(
                    self.spectrum_plot, observed, subtraction, normalization,
                    experiment_visible=experiment_visible, residual_visible=residual_visible,
                )
                color = "#000000" if settings.get("all_observed_black", False) else (
                    "#d81b60" if observed.kind == SignalKind.RAMAN else "#008ca8"
                )
                phases_by_spectrum[observed.id] = list(subtraction_legend_entries(
                    phase_info, drawn_samples, background=background is not None
                    and settings.get("subtraction_background_visible", True)
                    and settings.get("layer_background_visible", True),
                    experiment=experiment_visible, residual=residual_visible, residual_color=color,
                ))
                if subtraction is not None:
                    continue
            profile = self.project.profile_states.get(observed.id) if observed is not None else None
            results = list(profile.selected_results) if profile is not None else []
            visible_keys = set(profile.visible_selected_candidate_keys) if profile is not None else set()
            if observed is None and spectrum is None:
                results = list(self.project.working_references)
                visible_keys = set(self.project.visible_working_reference_keys)
            accepted = tuple(result for result in results if result.candidate.key in visible_keys)
            preview_key = None
            if (preview is not None and (observed is None or (active_visible and observed is primary))
                    and not any(item.candidate.key == preview.candidate.key for item in results)):
                preview_key = preview.candidate.key
                results.append(preview)
                visible_keys.add(preview_key)
            if not results and profile is None and observed is not None:
                continue
            drawn_samples = show_reference_layers(
                self.spectrum_plot,
                results,
                visible_keys,
                self.project.candidate_colors,
                residual_bands=profile.cumulative_unassigned_bands
                if (active_visible and observed is primary and profile is not None
                    and settings.get("layer_unknown_peaks_visible", True)) else None,
                observed=observed,
                preview_key=preview_key,
                preserve_view=primary is not None or (preserve_view and bool(self.project.working_references)),
                show_preview_profile=self._show_candidate_profile,
                display_offset=offset,
                clear_existing=False,
                fit_markers=not preserve_view,
                observed_bands=self.project.sample_bands.get(observed.id, ()) if observed is not None else (),
                relative_reference_profiles=observed is None and spectrum is None and bool(self.project.working_references),
                **reference_options,
            )
            entries = phases_by_spectrum.setdefault(observed.id, []) if observed is not None else working_legend
            entries.extend(reference_legend_entries(accepted, visible_keys, self.project.candidate_colors,
                                                    drawn_samples, standalone=observed is None))
        catalog_preview = getattr(self, "_reference_preview", None)
        if catalog_preview is not None and settings.get("layer_preview_peak_positions_visible", True):
            show_catalog_preview(self.spectrum_plot, catalog_preview, primary,
                                 show_profiles=reference_options["show_profiles"], show_bands=reference_options["show_bands"])
        self._apply_plot_appearance(spectrum=primary)
        self._redraw_plugin_layers(
            active_visible and not overlays and subtraction is None and detected is None
            and not normalized and not self._in_multi_spectra_mode(),
        )
        self.spectrum_plot.refresh_navigation(previous=previous, x_only=preserve_x_range and not preserve_view)
        show_spectrum_legends(
            self.spectrum_plot, [observed for observed, _ in displayed], phases_by_spectrum,
            settings=settings, multi=self._in_multi_spectra_mode() and subtraction is None,
            on_move=self._remember_spectrum_legend_position,
            independent_entries=working_legend,
        )
        if not getattr(self, "_band_annotation_layout_wired", False):
            view = self.spectrum_plot.getViewBox()
            view.sigRangeChanged.connect(self._reposition_band_annotations)
            view.sigResized.connect(self._reposition_band_annotations)
            self._band_annotation_layout_wired = True
        self._reposition_band_annotations()
        if axes_changed:
            self._sync_plot_settings_dialog()

    def _reposition_band_annotations(self, *_args) -> None:
        if self.spectrum_plot.isVisible():
            layout_band_annotations(self.spectrum_plot)

    def select_band(self, target) -> None:
        if type(target) is int:
            spectrum = self.active_spectrum()
            if spectrum is None:
                return
            target = band_target(spectrum.id, target)
        try:
            resolved = self.band_controller.select(target, before_focus=self._cancel_previous_spectrum_selection)
        except (OSError, ValueError) as exc:
            self.statusBar().showMessage(i18n.tr(str(exc)), 5000)
            return
        if resolved is None:
            return
        selection, index, _ = resolved
        if selection.changed:
            self._refresh_spectrum_selection(selection.spectrum, prepare_gain=False)
        else:
            self._redraw_active_spectrum(preserve_view=True)
        if self._active_processing_key == "bands" and hasattr(self._active_processing_panel, "select_band_row"):
            self._active_processing_panel.select_band_row(index)
        if not self.band_information_card.isVisible():
            self.band_information_card.set_view(self.band_controller.selected_card())
        self.band_information_card.show_anchored()

    def _sample_metadata_edited(self, metadata: dict[str, str]) -> None:
        from vibrational_finder.interface_model.measurement import edit_measurement

        spectrum = self.active_spectrum()
        if spectrum is None or not edit_measurement(self.document, spectrum.id, metadata):
            return
        if self.project.ui.plot_view_settings.get("bottom_axis_scale") == "nm" or (
            self.project.ui.plot_view_settings.get("top_axis_scale") == "nm"
        ):
            self._apply_plot_appearance()
            self._sync_plot_settings_dialog()

    def _restore_composition_filter_from_project(self) -> None:
        selection = ElementFilter.read(self.project.ui)
        self.element_states = selection.states
        self.selected_element_order = selection.required
        self.exclude_all_other_elements = selection.exclude_others
        self._refresh_composition_filter_view()

    def _refresh_composition_filter_view(self) -> None:
        if not hasattr(self, "composition_panel"):
            return
        for element in self.composition_panel.element_table.element_symbols:
            self.composition_panel.element_table.set_element_state(
                element, self.element_states.get(element, "neutral")
            )
        required = [item for item in self.selected_element_order if self.element_states.get(item) == "required"]
        excluded = sorted(item for item, state in self.element_states.items() if state == "excluded")
        def render_summary(label):
            parts = []
            if required:
                parts.append(i18n.tr("required: {elements}").replace("{elements}", ", ".join(required)))
            if excluded:
                parts.append(i18n.tr("excluded: {n}").replace("{n}", str(len(excluded))))
            label.setText(i18n.tr("Chemical filter: {filters}").replace("{filters}", "; ".join(parts))
                          if parts else i18n.tr("Chemical filter: none"))

        i18n.watch(self.composition_panel.filter_summary, "summary", render_summary)
        self.composition_panel.element_table.set_excluded_mode(self.exclude_all_other_elements)

    def _candidate_allowed(self, candidate: object) -> bool:
        return self._formula_allowed(str(getattr(candidate, "formula", "")))

    def _formula_allowed(self, formula: str) -> bool:
        return self._composition_query("", SignalKind.UNKNOWN).allows_formula(formula)

    def clear_search_view(self) -> None:
        self.composition_panel.query_edit.clear()
        self._invalidate_reference_browse()
        self.candidate_workspace.set_results([])

    def capture_workspace_state(self) -> WorkspaceState:
        sizes = self.map_tabs.main_sizes or self.workspace_splitter.sizes()
        try:
            ratios = normalize_splitter_ratios(sizes, 3)
        except ValueError:
            ratios = (0.18, 0.60, 0.22)
        try:
            center_ratios = normalize_splitter_ratios(self.map_tabs.center_sizes or self.center_splitter.sizes(), 2)
        except ValueError:
            center_ratios = (2 / 3, 1 / 3)
        try:
            composition_ratios = normalize_splitter_ratios(self.composition_panel.splitter.sizes(), 2)
        except ValueError:
            composition_ratios = (0.4, 0.6)
        return WorkspaceState(
            density=self._ui_scale_percent / 100.0,
            ui_scale_percent=self._ui_scale_percent,
            splitter_ratios={
                "main_splitter": ratios,
                "center_splitter": center_ratios,
                "composition_splitter": composition_ratios,
                # Read compatibility for the 1.0.4 modular preview.
                "main": ratios,
                "center": center_ratios,
            },
            table_column_proportions={
                "candidates": self._table_column_proportions(self.candidate_workspace.table),
                "accepted": self._table_column_proportions(self.accepted_components_workspace.table),
            },
            table_column_order={
                "candidates": self._table_column_order(self.candidate_workspace.table),
                "accepted": self._table_column_order(self.accepted_components_workspace.table),
            },
            plot_aspect_mode=self._plot_aspect_mode(),
        )

    def restore_workspace_state(self, state: WorkspaceState) -> None:
        self._ui_scale_percent = (
            state.ui_scale_percent
            if state.ui_scale_percent in INTERFACE_SCALE_PERCENTAGES
            else 100
        )
        if hasattr(self, "ui_scale_combo"):
            blocked = self.ui_scale_combo.blockSignals(True)
            self.ui_scale_combo.setCurrentText(f"UI {self._ui_scale_percent}%")
            self.ui_scale_combo.blockSignals(blocked)
        ratios = state.splitter_ratios.get("main_splitter", state.splitter_ratios.get("main"))
        if ratios is not None:
            try:
                normalized = normalize_splitter_ratios(ratios, 3)
            except (TypeError, ValueError):
                normalized = None
            if normalized is not None:
                self._set_splitter_ratios(self.workspace_splitter, normalized)
        center_ratios = state.splitter_ratios.get("center_splitter", state.splitter_ratios.get("center"))
        if center_ratios is not None:
            try:
                normalized_center = normalize_splitter_ratios(center_ratios, 2)
            except (TypeError, ValueError):
                normalized_center = None
            if normalized_center is not None:
                self._set_splitter_ratios(self.center_splitter, normalized_center)
        composition_ratios = state.splitter_ratios.get("composition_splitter")
        if composition_ratios is not None:
            try:
                normalized_composition = normalize_splitter_ratios(composition_ratios, 2)
            except (TypeError, ValueError):
                normalized_composition = None
            if normalized_composition is not None:
                self._set_splitter_ratios(self.composition_panel.splitter, normalized_composition)
        self._restore_table_layout(
            self.candidate_workspace.table,
            state.table_column_proportions.get("candidates"),
            state.table_column_order.get("candidates"),
        )
        self._restore_table_layout(
            self.accepted_components_workspace.table,
            state.table_column_proportions.get("accepted"),
            state.table_column_order.get("accepted"),
        )

    @staticmethod
    def _table_column_proportions(table) -> tuple[float, ...]:
        if hasattr(table, "column_layout_state"):
            return tuple(table.column_layout_state()["proportions"])
        widths = tuple(max(1, table.columnWidth(index)) for index in range(table.columnCount()))
        total = sum(widths)
        return tuple(width / total for width in widths)

    @staticmethod
    def _table_column_order(table) -> tuple[int, ...]:
        header = table.horizontalHeader()
        return tuple(header.logicalIndex(visual) for visual in range(table.columnCount()))

    @staticmethod
    def _restore_table_layout(table, proportions, order) -> None:
        count = table.columnCount()
        if hasattr(table, "restore_column_layout"):
            table.restore_column_layout({"proportions": proportions, "order": order})
            return
        if isinstance(order, (list, tuple)) and len(order) == count and set(order) == set(range(count)):
            header = table.horizontalHeader()
            for visual, logical in enumerate(order):
                current = header.visualIndex(int(logical))
                if current != visual:
                    header.moveSection(current, visual)
        if isinstance(proportions, (list, tuple)) and len(proportions) == count:
            try:
                normalized = normalize_splitter_ratios(proportions, count)
            except (TypeError, ValueError):
                return
            available = max(count, table.viewport().width())
            for column, ratio in enumerate(normalized):
                table.setColumnWidth(column, max(6, round(available * ratio)))

    @staticmethod
    def _set_splitter_ratios(splitter: QSplitter, ratios: tuple[float, ...]) -> None:
        available = sum(splitter.sizes())
        if available <= 0:
            available = max(100, splitter.width() - splitter.handleWidth() * (splitter.count() - 1))
        splitter.setSizes([max(1, round(value * available)) for value in ratios])

    def apply_native_theme(self, dark: bool) -> None:
        active_id = self.project.active_spectrum_key
        view_range = self.spectrum_plot.viewRange()
        self._dark_theme = bool(dark)
        self.setStyleSheet(window_style(self._dark_theme))
        self.top_toolbar._apply_style(self._dark_theme)
        # The scientific canvas is paper-like in both application themes.
        # XRD keeps the plot independent from surrounding chrome; Raman/FTIR
        # uses the same rule so figures never change appearance with macOS.
        self.spectrum_plot.setBackground("#ffffff")
        for axis_name in ("bottom", "left", "top", "right"):
            axis = self.spectrum_plot.getAxis(axis_name)
            axis.setPen("#111111")
            axis.setTextPen("#111111")
        self.project.active_spectrum_key = active_id
        self.spectrum_plot.setRange(xRange=view_range[0], yRange=view_range[1], padding=0)
        self.centralWidget().style().unpolish(self.centralWidget())
        self.centralWidget().style().polish(self.centralWidget())
        self._applied_density = None
        self._update_interface_scaling()

    def _set_interface_scale(self, percent: int) -> None:
        self._ui_scale_percent = percent
        self._applied_density = None
        self._update_interface_scaling()
        self.workspace_preferences.save(self.capture_workspace_state())

    def _update_interface_scaling(self) -> None:
        if self._interface_scaling:
            return
        self._interface_scaling = True
        try:
            factor = interface_density_factor(self.width(), self.height(), self._ui_scale_percent)
            self.ui_density_factor = factor
            if factor != self._applied_density:
                self._density.apply(self, factor, self.interface_scale)
                self._applied_density = factor
            self._layout_state.apply_lock()
            self.layout().activate()
            self._layout_state.apply_proportions()
            self.composition_panel.element_table._fit_cells_to_area()
        finally:
            self._interface_scaling = False

    def is_workspace_layout_editable(self) -> bool:
        return not self._layout_state.pinned

    def begin_workspace_layout_edit(self) -> None:
        self._layout_state.set_pinned(False)

    def save_workspace_layout(self) -> None:
        captured = self.capture_workspace_state()
        self.workspace_preferences.save(captured)
        self._layout_state.set_pinned(True)

    def _set_workspace_layout_editable(self, editable: bool) -> None:
        self._layout_state.set_pinned(not editable)

    def _remember_splitter_ratio(self, name: str, splitter: QSplitter) -> None:
        if not self._layout_state.pinned:
            self._layout_state.remember_splitter_proportions(name, splitter)

    def showEvent(self, event: QShowEvent) -> None:  # type: ignore[override]
        super().showEvent(event)
        from vibrational_finder.apps.frontend_phases import warm_search
        QTimer.singleShot(0, warm_search)
        self._update_interface_scaling()
        self._layout_state.apply_proportions()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        if hasattr(self, "_interface_scale_timer"):
            self._interface_scale_timer.start(0)

    def closeEvent(self, event: QCloseEvent) -> None:  # type: ignore[override]
        if self._defer_close_for_folder_import():
            event.ignore()
            return
        if self.source_settings_panel.reference_io_busy():
            self.statusBar().showMessage(i18n.tr("Wait for the reference file operation to finish."), 5000)
            event.ignore()
            return
        if self.plugin_data_export_busy():
            self.statusBar().showMessage(i18n.tr("Wait for the spectrum export to finish."), 5000)
            event.ignore()
            return
        if not self._prepare_project_close():
            event.ignore()
            return
        dialog = getattr(self, "_plugin_manager_dialog", None)
        if dialog is not None and not dialog.shutdown_background_activations():
            self.statusBar().showMessage(i18n.tr("Wait for the background plugin check to stop."), 5000)
            event.ignore()
            return
        background_drained = self.native_background_job_controller.shutdown()
        processing_drained = self.numerical_processing_job_controller.shutdown()
        plugin_match_drained = self.plugin_match_job_controller.shutdown()
        custom_job = getattr(self, "_custom_analysis_job", None)
        custom_drained = custom_job is None or custom_job.shutdown()
        workflow_job = getattr(self, "_workflow_pipeline_job", None)
        workflow_drained = workflow_job is None or workflow_job.shutdown(timeout_ms=50)
        presentation_job = self._plugin_presentation_job
        presentation_drained = presentation_job is None or presentation_job.shutdown(timeout_ms=50)
        analysis_preview_job = self._analysis_preview_job
        analysis_preview_drained = analysis_preview_job is None or analysis_preview_job.shutdown(timeout_ms=50)
        if not all((background_drained, processing_drained, plugin_match_drained,
                    custom_drained, workflow_drained, presentation_drained, analysis_preview_drained)):
            self.cancel_processing_preview()
            self.statusBar().showMessage(i18n.tr("Wait for the background calculation to finish."), 5000)
            event.ignore()
            return
        self._close_plugin_analysis_result()
        captured = self.capture_workspace_state()
        self.workspace_preferences.save(captured)
        self._layout_state.save()
        self._clear_phase_deconvolution()
        self.phase_subtraction_job_controller.shutdown()
        self.map_tabs.reset()
        self._shutdown_analysis_jobs()
        super().closeEvent(event)
        if event.isAccepted():
            self._history_timer.stop()
            self.desktop_commands.close()
            self.document.close_workbench()

