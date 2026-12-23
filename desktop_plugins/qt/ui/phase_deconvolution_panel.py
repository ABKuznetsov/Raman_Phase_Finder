from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
    QWidget,
)

from vibrational_finder.ui import language as i18n
from vibrational_finder.models import SpectralBand
from vibrational_finder.interface_model.plot_controls import PHASE_DISPLAY
from vibrational_finder.interface_model.phase_editor import peak_models, phase_rows, shape_label, trace_controls
from vibrational_finder.plugins import get_registry
from vibrational_finder.plugins.peak_shapes import GAUSSIAN_ID, GAUSSIAN_VERSION


class PhaseDeconvolutionPanel(QWidget):
    DISPLAY_COLUMNS = PHASE_DISPLAY.columns

    saveRequested = Signal()
    exportRequested = Signal()
    cancelRequested = Signal()
    displayChanged = Signal(dict)
    peakShapeChanged = Signal(str, str)

    def __init__(
        self, phases: dict[str, tuple[str, str, tuple[SpectralBand, ...]]],
        layer_settings: dict, *, display_spec=PHASE_DISPLAY, settings=None,
        peak_shape: tuple[str, str] = (GAUSSIAN_ID, GAUSSIAN_VERSION),
    ) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 2)
        description = i18n.label(
            "Accepted phases are subtracted automatically. The table controls only what is shown.",
        )
        description.setWordWrap(True)
        layout.addWidget(description)
        shape_row = QHBoxLayout()
        shape_label = i18n.label("Peak shape")
        self.peak_shape_combo = QComboBox()
        i18n.caption(self.peak_shape_combo, "Fit each measured band with the selected peak model.", "setToolTip")
        shape_label.setBuddy(self.peak_shape_combo)
        self.refresh_peak_shapes(peak_shape)
        self.peak_shape_combo.currentIndexChanged.connect(lambda _: self.peakShapeChanged.emit(*self.peak_shape()))
        shape_row.addWidget(shape_label)
        shape_row.addWidget(self.peak_shape_combo, 1)
        layout.addLayout(shape_row)
        self.DISPLAY_COLUMNS = display_spec.columns
        display = QGridLayout()
        self.traces = display_spec.traces
        self.trace_boxes = {}
        for i, toggle in enumerate(trace_controls(settings or {}, self.traces)):
            key = toggle.field
            box = i18n.caption(QCheckBox(), toggle.label)
            self.trace_boxes[key] = box
            box.setChecked(toggle.checked)
            box.toggled.connect(lambda checked, field=key: self.displayChanged.emit(
                {"field": field, "visible": checked}))
            display.addWidget(box, i // 2, i % 2)
        layout.addLayout(display)
        table = QTableWidget(0, len(self.DISPLAY_COLUMNS) + 1, self)
        table.setObjectName("deconvolutionPhaseTable")
        self.phase_table = table
        i18n.headers(table, ("Phase", *(label for label, _key, _default in self.DISPLAY_COLUMNS)))
        i18n.header_tips(table, ("", *(label for label, _, _ in self.DISPLAY_COLUMNS)))
        table.verticalHeader().hide()
        table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        table.setColumnWidth(0, 130)
        table.setHorizontalScrollMode(QTableWidget.ScrollMode.ScrollPerPixel)
        self.set_phases(phases, layer_settings)
        table.itemChanged.connect(self._layer_changed)
        header.geometriesChanged.connect(self._fit_table_height)
        table.horizontalScrollBar().rangeChanged.connect(self._fit_table_height)
        layout.addWidget(table)
        row = QHBoxLayout()
        row.addStretch()
        self.save_button = i18n.caption(QPushButton(), "Save spectrum")
        self.save_button.setEnabled(False)
        self.save_button.clicked.connect(self.saveRequested)
        row.addWidget(self.save_button)
        self.export_button = i18n.caption(QPushButton(), "Export figure…")
        self.export_button.setObjectName("exportDeconvolutionFigure")
        i18n.caption(self.export_button, "Export the current plot with its visible curves, markers and labels.", "setToolTip")
        self.export_button.setEnabled(False)
        self.export_button.clicked.connect(self.exportRequested)
        row.addWidget(self.export_button)
        close_button = i18n.caption(QPushButton(), "Close")
        close_button.clicked.connect(self.cancelRequested)
        row.addWidget(close_button)
        layout.addLayout(row)
        self.status = i18n.caption(QLabel(), "" if phases else "Accept a phase with reference bands first.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

    def peak_shape(self) -> tuple[str, str]:
        identifier, version = self.peak_shape_combo.currentData()
        return identifier, version

    def refresh_peak_shapes(self, selected: tuple[str, str] | None = None) -> None:
        combo = self.peak_shape_combo
        selected = selected or combo.currentData() or (GAUSSIAN_ID, GAUSSIAN_VERSION)
        models = peak_models(selected, get_registry())
        with QSignalBlocker(combo):
            combo.clear()
            for model in models:
                combo.addItem(shape_label(model), (model.id, model.version))
                if not model.available:
                    combo.model().item(combo.count() - 1).setEnabled(False)
            combo.setCurrentIndex(next(i for i, m in enumerate(models) if (m.id, m.version) == selected))

    def set_phases(self, phases: dict[str, tuple[str, str, tuple[SpectralBand, ...]]], layer_settings: dict) -> None:
        self.phases = phases
        self._phase_keys = tuple(phases)
        table = self.phase_table
        with QSignalBlocker(table):
            table.setRowCount(len(phases))
            for row, (name, color, bands) in enumerate(phases.values()):
                phase = QTableWidgetItem(name)
                phase.setFlags(Qt.ItemFlag.ItemIsEnabled)
                phase.setData(Qt.ItemDataRole.DecorationRole, QColor(color))
                phase.setToolTip(f"{name} · {len(bands)} reference bands")
                table.setItem(row, 0, phase)
                for column, (label, _key, _default) in enumerate(self.DISPLAY_COLUMNS, 1):
                    item = QTableWidgetItem()
                    item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                    item.setToolTip(f"Show {label.lower()} — {name}")
                    table.setItem(row, column, item)
            self.sync_layers(layer_settings)
        self._fit_table_height()
        table.setVisible(bool(phases))

    def _layer_changed(self, item: QTableWidgetItem) -> None:
        if item.column() > 0:
            field = self.DISPLAY_COLUMNS[item.column() - 1][1]
            self.displayChanged.emit({"phase": self._phase_keys[item.row()], "field": field,
                                      "visible": item.checkState() == Qt.CheckState.Checked})

    def _fit_table_height(self, *_args) -> None:
        table = self.phase_table
        header = table.horizontalHeader()
        scrollbar = table.horizontalScrollBar()
        height = max(header.height(), header.sizeHint().height()) + 2 * table.frameWidth() + 4
        height += sum(table.rowHeight(row) for row in range(min(table.rowCount(), 6)))
        if scrollbar.maximum() > 0:
            height += scrollbar.sizeHint().height()
        if table.minimumHeight() != height:
            table.setFixedHeight(height)

    def sync_traces(self, settings: dict) -> None:
        for toggle in trace_controls(settings, self.traces):
            box = self.trace_boxes[toggle.field]
            with QSignalBlocker(box):
                box.setChecked(toggle.checked)

    def sync_layers(self, layer_settings: dict) -> None:
        with QSignalBlocker(self.phase_table):
            for row, phase in enumerate(phase_rows(self.phases, layer_settings, self.DISPLAY_COLUMNS)):
                for column, control in enumerate(phase.controls, 1):
                    self.phase_table.item(row, column).setCheckState(
                        Qt.CheckState.Checked if control.checked else Qt.CheckState.Unchecked)

    def update_fit(self, status: str, *, can_save: bool = False, can_export: bool = False) -> None:
        i18n.caption(self.status, status)
        self.save_button.setEnabled(can_save)
        self.export_button.setEnabled(can_export)
