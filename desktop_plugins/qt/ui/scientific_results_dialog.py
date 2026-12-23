"""Read-only views of already materialized scientific results."""
from __future__ import annotations

import pyqtgraph as pg
from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel,
    QListWidget, QListWidgetItem, QPushButton, QScrollArea, QSplitter, QStackedWidget,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from vibrational_finder.ui import language as i18n
from vibrational_finder.plugin_api.artifacts import ScientificArtifact, SpectrumResult
from vibrational_finder.plugin_api.frontend import (
    CAPTURE_BANDS, CAPTURE_PHASES, CAPTURE_REFERENCES, CAPTURE_SPECTRUM,
    CANCEL_ANALYSIS, CANCEL_WORKFLOW, LIST_ANALYSES, LIST_WORKFLOWS, OPEN_WORKFLOW, SUMMARIZE_SPECTRUM,
)
from vibrational_finder.interface_model.scientific_results import (
    RESULT_ACTIONS, RESULT_PAGE_SIZE, result_content, result_label, result_provenance,
)
from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.plugin_api.workflow import ArtifactBinding



def _plain_label(name: str, text: str = "") -> QLabel:
    label = QLabel(text)
    label.setObjectName(name)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    label.setWordWrap(True)
    return label


class ScientificResultsDialog(QDialog):
    """Render an ordered snapshot of artifacts without invoking any method."""

    captureSpectrumRequested = Signal()
    captureBandsRequested = Signal()
    captureReferencesRequested = Signal()
    captureAcceptedPhasesRequested = Signal()
    summarizeRequested = Signal(object)
    customAnalysisRequested = Signal(object)
    cancelCustomAnalysisRequested = Signal()
    workflowRequested = Signal()
    workflowRecipeRequested = Signal()
    cancelWorkflowRequested = Signal()

    def __init__(self, parent=None, *, read_only: bool = False) -> None:
        super().__init__(parent)
        self.setObjectName("scientificResultsDialog")
        i18n.caption(self, "Scientific Results", "setWindowTitle")
        self.resize(900, 560)
        self._artifacts: dict[ArtifactRef, ScientificArtifact] = {}
        self._read_only = read_only
        self._custom_running = False
        self._workflow_available = False
        self._workflow_running = False

        self._capture_spectrum = i18n.caption(QPushButton(), RESULT_ACTIONS[CAPTURE_SPECTRUM].label)
        self._capture_spectrum.setObjectName("captureSpectrumButton")
        self._capture_spectrum.clicked.connect(self.captureSpectrumRequested)
        self._capture_bands = i18n.caption(QPushButton(), RESULT_ACTIONS[CAPTURE_BANDS].label)
        self._capture_bands.setObjectName("captureBandsButton")
        self._capture_bands.clicked.connect(self.captureBandsRequested)
        self._capture_references = i18n.caption(QPushButton(), RESULT_ACTIONS[CAPTURE_REFERENCES].label)
        self._capture_references.setObjectName("captureReferencesButton")
        self._capture_references.setToolTip(
            "Save lines from the current shortlist and working references, or embedded project cards "
            "when neither is present. No source search or profile fitting is run.",
        )
        self._capture_references.clicked.connect(self.captureReferencesRequested)
        self._capture_accepted_phases = i18n.caption(QPushButton(), RESULT_ACTIONS[CAPTURE_PHASES].label)
        self._capture_accepted_phases.setObjectName("captureAcceptedPhasesButton")
        self._capture_accepted_phases.setToolTip(
            "Save the current measurement's manually accepted phases and their alignment shifts.",
        )
        self._capture_accepted_phases.clicked.connect(self.captureAcceptedPhasesRequested)
        self._summarize = i18n.caption(QPushButton(), RESULT_ACTIONS[SUMMARIZE_SPECTRUM].label)
        self._summarize.setObjectName("summarizeSpectrumButton")
        self._summarize.clicked.connect(self._summarize_selected)
        self._run_custom = i18n.caption(QPushButton(), RESULT_ACTIONS[LIST_ANALYSES].label)
        self._run_custom.setObjectName("runCustomAnalysisButton")
        self._run_custom.clicked.connect(self._run_custom_selected)
        self._cancel_custom = i18n.caption(QPushButton(), RESULT_ACTIONS[CANCEL_ANALYSIS].label)
        self._cancel_custom.setObjectName("cancelCustomAnalysisButton")
        self._cancel_custom.clicked.connect(self.cancelCustomAnalysisRequested)
        self._run_workflow = i18n.caption(QPushButton(), RESULT_ACTIONS[LIST_WORKFLOWS].label)
        self._run_workflow.setObjectName("runWorkflowButton")
        self._run_workflow.clicked.connect(self.workflowRequested)
        self._open_workflow_recipe = i18n.caption(QPushButton(), RESULT_ACTIONS[OPEN_WORKFLOW].label)
        self._open_workflow_recipe.setObjectName("openWorkflowRecipeButton")
        self._open_workflow_recipe.clicked.connect(self.workflowRecipeRequested)
        self._cancel_workflow = i18n.caption(QPushButton(), RESULT_ACTIONS[CANCEL_WORKFLOW].label)
        self._cancel_workflow.setObjectName("cancelWorkflowButton")
        self._cancel_workflow.clicked.connect(self.cancelWorkflowRequested)
        controls_widget = QWidget(self)
        controls = QVBoxLayout(controls_widget)
        controls.setContentsMargins(0, 0, 0, 0)
        for buttons in (
            (self._capture_spectrum, self._capture_bands, self._capture_references, self._capture_accepted_phases),
            (self._summarize, self._run_custom, self._run_workflow, self._open_workflow_recipe,
             self._cancel_custom, self._cancel_workflow),
        ):
            row = QHBoxLayout()
            for button in buttons:
                row.addWidget(button)
                if read_only:
                    button.hide()
            row.addStretch()
            controls.addLayout(row)
        if read_only:
            controls_widget.hide()

        self._list = QListWidget()
        self._list.setObjectName("scientificArtifactList")
        self._list.setAccessibleName("Saved scientific results")
        self._list.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._list.currentItemChanged.connect(self._render_selected)

        self._title = _plain_label("scientificResultTitle")
        self._provenance = _plain_label("scientificResultProvenance")
        self._provenance.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self._provenance_view = QScrollArea()
        self._provenance_view.setWidget(self._provenance)
        self._provenance_view.setWidgetResizable(True)
        self._provenance_view.setFrameShape(QFrame.Shape.NoFrame)
        self._provenance_view.setMaximumHeight(140)
        self._empty = _plain_label("scientificResultEmpty", "No scientific results captured yet.")
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._scalar = _plain_label("scientificResultScalar")
        self._scalar.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._plot = pg.PlotWidget()
        self._plot.setObjectName("scientificResultSpectrum")
        self._plot.setMenuEnabled(False)
        self._axes = _plain_label("scientificResultAxes")
        spectrum_page = QWidget()
        spectrum_layout = QVBoxLayout(spectrum_page)
        spectrum_layout.setContentsMargins(0, 0, 0, 0)
        spectrum_layout.addWidget(self._plot, 1)
        spectrum_layout.addWidget(self._axes)

        self._table = QTableWidget()
        self._table.setObjectName("scientificResultTable")
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table_rows: tuple[tuple, ...] = ()
        self._table_offset = 0
        self._rows_info = _plain_label("scientificResultRows")
        self._previous_page = i18n.caption(QPushButton(), "Previous page")
        self._previous_page.setObjectName("scientificResultPreviousPage")
        self._previous_page.clicked.connect(lambda: self._move_table_page(-1))
        self._next_page = i18n.caption(QPushButton(), "Next page")
        self._next_page.setObjectName("scientificResultNextPage")
        self._next_page.clicked.connect(lambda: self._move_table_page(1))
        pagination = QHBoxLayout()
        pagination.addWidget(self._rows_info, 1)
        pagination.addWidget(self._previous_page)
        pagination.addWidget(self._next_page)
        table_page = QWidget()
        table_layout = QVBoxLayout(table_page)
        table_layout.setContentsMargins(0, 0, 0, 0)
        table_layout.addWidget(self._table, 1)
        table_layout.addLayout(pagination)

        self._stack = QStackedWidget()
        for page in (self._empty, self._scalar, spectrum_page, table_page):
            self._stack.addWidget(page)
        self._spectrum_page, self._table_page = spectrum_page, table_page
        detail = QWidget()
        detail_layout = QVBoxLayout(detail)
        detail_layout.setContentsMargins(0, 0, 0, 0)
        detail_layout.addWidget(self._title)
        detail_layout.addWidget(self._provenance_view)
        detail_layout.addWidget(self._stack, 1)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self._list)
        splitter.addWidget(detail)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([220, 680])
        self._status = _plain_label("scientificResultStatus")
        self._workflow_outputs = QWidget()
        output_layout = QHBoxLayout(self._workflow_outputs)
        output_layout.setContentsMargins(0, 0, 0, 0)
        output_label = i18n.label("Workflow output:")
        self._workflow_output = QComboBox()
        self._workflow_output.setObjectName("workflowOutputSelector")
        output_label.setBuddy(self._workflow_output)
        output_layout.addWidget(output_label)
        output_layout.addWidget(self._workflow_output, 1)
        self._workflow_output.activated.connect(self._select_workflow_output)
        self._workflow_outputs.hide()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.close)
        layout = QVBoxLayout(self)
        layout.addWidget(controls_widget)
        layout.addWidget(splitter, 1)
        layout.addWidget(self._status)
        layout.addWidget(self._workflow_outputs)
        layout.addWidget(buttons)
        self.set_capture_enabled(False, bands=False)
        self._render_selected()

    def set_capture_enabled(
        self, enabled: bool, *, bands: bool, references: bool = False, accepted_phases: bool = False,
    ) -> None:
        self._capture_allowed, self._capture_bands_allowed = enabled, bands
        self._capture_references_allowed, self._capture_accepted_phases_allowed = references, accepted_phases
        self._sync_actions()

    def _sync_actions(self) -> None:
        ready = not (self._read_only or self._custom_running or self._workflow_running)
        artifact = self._selected_artifact()
        self._capture_spectrum.setEnabled(ready and self._capture_allowed)
        self._capture_bands.setEnabled(ready and self._capture_allowed and self._capture_bands_allowed)
        self._capture_references.setEnabled(ready and self._capture_references_allowed)
        self._capture_accepted_phases.setEnabled(ready and self._capture_allowed and self._capture_accepted_phases_allowed)
        self._summarize.setEnabled(ready and artifact is not None and isinstance(artifact.payload, SpectrumResult))
        self._run_custom.setEnabled(ready and artifact is not None)
        self._run_workflow.setVisible(not self._read_only and self._workflow_available)
        self._run_workflow.setEnabled(ready and self._workflow_available)
        self._open_workflow_recipe.setEnabled(ready)
        self._cancel_custom.setVisible(not self._read_only and self._custom_running)
        self._cancel_workflow.setVisible(not self._read_only and self._workflow_running)

    def set_status(self, message: str) -> None:
        self._status.setText(message)

    def set_artifacts(self, artifacts: tuple[ScientificArtifact, ...]) -> None:
        selected = self.selected_ref()
        self._artifacts = {artifact.ref: artifact for artifact in artifacts}
        with QSignalBlocker(self._list):
            self._list.clear()
            row = 0
            for index, artifact in enumerate(artifacts):
                item = QListWidgetItem(result_label(artifact))
                item.setData(Qt.ItemDataRole.UserRole, artifact.ref)
                self._list.addItem(item)
                if selected == artifact.ref:
                    row = index
            self._list.setCurrentRow(row if artifacts else -1)
        self._render_selected()

    def selected_ref(self) -> ArtifactRef | None:
        item = self._list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def select_ref(self, ref: ArtifactRef) -> None:
        for row in range(self._list.count()):
            if self._list.item(row).data(Qt.ItemDataRole.UserRole) == ref:
                self._list.setCurrentRow(row)
                return

    def set_custom_analysis_running(self, running: bool) -> None:
        self._custom_running = running
        self._sync_actions()

    def set_workflow_available(self, available: bool) -> None:
        self._workflow_available = available
        self._sync_actions()

    def set_workflow_running(self, running: bool) -> None:
        self._workflow_running = running
        self._sync_actions()

    def set_workflow_outputs(self, outputs: tuple[ArtifactBinding, ...]) -> None:
        self._workflow_output.clear()
        for output in outputs:
            if output.artifact in self._artifacts:
                self._workflow_output.addItem(f"{output.name} · {output.artifact.kind}", output.artifact)
        self._workflow_outputs.setVisible(self._workflow_output.count() > 0)
        self._select_workflow_output()

    def _select_workflow_output(self, *_args) -> None:
        ref = self._workflow_output.currentData()
        if isinstance(ref, ArtifactRef):
            self.select_ref(ref)

    def _run_custom_selected(self) -> None:
        if self._run_custom.isEnabled() and (ref := self.selected_ref()) is not None:
            self.customAnalysisRequested.emit(ref)

    def _selected_artifact(self) -> ScientificArtifact | None:
        return self._artifacts.get(self.selected_ref())

    def _summarize_selected(self) -> None:
        artifact = self._selected_artifact()
        if self._summarize.isEnabled() and artifact is not None and isinstance(artifact.payload, SpectrumResult):
            self.summarizeRequested.emit(artifact.ref)

    def _render_selected(self, *_args) -> None:
        artifact = self._selected_artifact()
        self._sync_actions()
        self._provenance_view.setVisible(artifact is not None)
        if artifact is None:
            self._title.clear()
            self._provenance.clear()
            self._stack.setCurrentWidget(self._empty)
            return
        self._title.setText(artifact.title)
        self._provenance.setText(result_provenance(artifact, self._artifacts))
        content = result_content(artifact.payload)
        if content.scalar is not None:
            self._scalar.setText(content.scalar)
            self._stack.setCurrentWidget(self._scalar)
        elif content.spectrum is not None:
            self._show_spectrum(content.spectrum)
        else:
            self._show_table(content.columns, content.rows)

    def _show_spectrum(self, spectrum) -> None:
        self._plot.clear()
        # SpectrumResult has a validated point limit. Keep the full trace so
        # display-only sampling cannot hide a narrow Raman peak.
        self._plot.plot(spectrum.x, spectrum.y, pen=pg.mkPen("#4285c5", width=1.5))
        self._plot.enableAutoRange()
        self._axes.setText(
            f"X: {spectrum.x_unit or 'unit unknown'} · Y: {spectrum.y_unit or 'unit unknown'}"
            f" · {len(spectrum.x):,} points",
        )
        self._stack.setCurrentWidget(self._spectrum_page)

    def _show_table(self, headers: tuple[str, ...], rows: tuple[tuple, ...]) -> None:
        table = self._table
        table.clear()
        table.setColumnCount(len(headers))
        table.setHorizontalHeaderLabels(headers)
        self._table_rows = rows
        self._table_offset = 0
        self._render_table_page()
        self._stack.setCurrentWidget(self._table_page)

    def _move_table_page(self, direction: int) -> None:
        offset = self._table_offset + direction * RESULT_PAGE_SIZE
        if 0 <= offset < len(self._table_rows):
            self._table_offset = offset
            self._render_table_page()

    def _render_table_page(self) -> None:
        table = self._table
        start = self._table_offset
        total = len(self._table_rows)
        end = min(start + RESULT_PAGE_SIZE, total)
        rows = self._table_rows[start:end]
        table.clearContents()
        table.setRowCount(len(rows))
        for row, values in enumerate(rows):
            for column, value in enumerate(values):
                table.setItem(row, column, QTableWidgetItem("—" if value is None else str(value)))
        table.resizeColumnsToContents()
        table.scrollToTop()
        paginated = total > RESULT_PAGE_SIZE
        self._previous_page.setVisible(paginated)
        self._next_page.setVisible(paginated)
        self._previous_page.setEnabled(start > 0)
        self._next_page.setEnabled(end < total)
        if not paginated:
            caption = f"{total:,} rows"
        elif start + 1 == end:
            caption = f"Showing row {end:,} of {total:,}"
        else:
            caption = f"Showing {start + 1:,}–{end:,} of {total:,} rows"
        self._rows_info.setText(caption)
