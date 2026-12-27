from __future__ import annotations

from uuid import uuid4

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from vibrational_finder.ui import language as i18n
from vibrational_finder.core.models import SignalKind
from vibrational_finder.band_controller import BandController
from vibrational_finder.band_detection import BandDetectionOptions
from vibrational_finder.interface_model.processing import processing_section
from vibrational_finder.ui.processing_form import ProcessingForm
from vibrational_finder.ui.wrapping_layout import WrappingLayout
from vibrational_finder.interface_model.bands import BAND_COLUMNS
from vibrational_finder.models import SpectralBand
from vibrational_finder.plugin_api.background import MethodRef
from vibrational_finder.plugin_api.frontend import ProcessingMethod
from vibrational_finder.ui.numerical_method_fields import (
    NumericalMethodFields, refresh_method_choices, select_method_choice,
)


class BandWorkspace(QWidget):
    bandSelected = Signal(int)
    bandsChanged = Signal()
    detectRequested = Signal()
    applyDetectedRequested = Signal()
    previewInvalidated = Signal()
    addRequested = Signal()
    deleteRequested = Signal(int)
    editRequested = Signal(int, str, str)
    COLUMNS = BAND_COLUMNS

    def __init__(self, controller: BandController, parent: QWidget | None = None, *, section=None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.current_spectrum_id: str | None = None
        self._row_ids: list[str] = []
        self._updating = False
        self._external_methods: dict[MethodRef, ProcessingMethod] = {}
        self.method_combo = QComboBox()
        i18n.choice(self.method_combo, "Built-in band detection", "builtin")
        self._external = NumericalMethodFields()

        self.controls = ProcessingForm(section or processing_section("bands"))
        form = self._builtin_form = self.controls.layout
        fields = self.controls.widgets
        self.prominence_spin, self.distance_spin = fields["min_prominence"], fields["min_distance_cm1"]
        self.width_spin, self.max_bands_spin = fields["min_width_cm1"], fields["max_bands"]
        self.direction_combo, self.backend_combo = fields["direction"], fields["backend"]
        self.fit_peaks_checkbox = fields["fit_peaks"]

        self.detect_button = i18n.caption(QPushButton(), self.controls.section.action_label)
        self.apply_detected_button = i18n.caption(QPushButton(), self.controls.section.apply_label)
        self.apply_detected_button.setEnabled(False)
        self.cancel_preview_button = i18n.caption(QPushButton(), "Cancel")
        self.cancel_preview_button.setEnabled(False)
        self.add_button = i18n.caption(QPushButton(), "Add manual band")
        self.delete_button = i18n.caption(QPushButton(), "Delete selected")
        self.detect_button.clicked.connect(self.detect_preview)
        self.apply_detected_button.clicked.connect(self.apply_detected)
        self.cancel_preview_button.clicked.connect(self.invalidate_preview)
        self.add_button.clicked.connect(self.add_manual_band)
        self.delete_button.clicked.connect(self.delete_selected_band)
        buttons = WrappingLayout()
        for button in (self.detect_button, self.apply_detected_button, self.cancel_preview_button, self.add_button, self.delete_button):
            buttons.addWidget(button)

        self.pending_label = QLabel()
        self.pending_label.setTextFormat(Qt.TextFormat.PlainText)
        self.pending_label.setWordWrap(True)
        self.error_label = QLabel()
        self.error_label.setTextFormat(Qt.TextFormat.PlainText)
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet("color: #c62828;")
        self.table = QTableWidget(0, len(self.COLUMNS))
        i18n.headers(self.table, tuple(item[0] for item in self.COLUMNS))
        i18n.header_tips(self.table, ("", "", "", "", "Mode or symmetry label, e.g. ν₁ (A₁g).",
                                      "Vibration assignment, e.g. Mo–O stretching."))
        self.table.cellChanged.connect(self._cell_changed)
        self.table.itemSelectionChanged.connect(self._selection_changed)

        layout = QVBoxLayout(self)
        method_form = QFormLayout()
        method_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        method_form.addRow(i18n.label("Method"), self.method_combo)
        layout.addLayout(method_form)
        layout.addLayout(form)
        layout.addWidget(self._external)
        layout.addLayout(buttons)
        layout.addWidget(self.pending_label)
        layout.addWidget(self.error_label)
        layout.addWidget(self.table)
        self.method_combo.currentIndexChanged.connect(self._method_changed)
        self._external.changed.connect(self.invalidate_preview)
        self.controls.on_change(self.invalidate_preview)

    def set_methods(self, methods: tuple[ProcessingMethod, ...]) -> None:
        previous = self.external_method()
        self._external_methods = {spec.method: spec for spec in methods}
        refresh_method_choices(self.method_combo, 1, methods)
        self._show_method_fields()
        if self.external_method() != previous:
            self.invalidate_preview()

    def external_method(self) -> ProcessingMethod | None:
        method = self.method_combo.currentData()
        return self._external_methods.get(method) if isinstance(method, MethodRef) else None

    def select_external_method(self, method: MethodRef) -> bool:
        if not select_method_choice(self.method_combo, method):
            return False
        self._show_method_fields()
        self.invalidate_preview()
        return True

    def external_parameters(self, method: MethodRef) -> dict[str, float | int]:
        return self._external.parameters(method)

    def _show_method_fields(self) -> None:
        spec = self.external_method()
        for field in self.controls.widgets.values():
            self._builtin_form.setRowVisible(field, spec is None)
        self._external.select(spec)

    def _method_changed(self, _index: int) -> None:
        self._show_method_fields()
        self.invalidate_preview()

    def set_preview(self, message: str, *, can_apply: bool = False, error: bool = False) -> None:
        i18n.caption(self.pending_label, "" if error else message)
        self.error_label.setText(message if error else "")
        self.apply_detected_button.setEnabled(can_apply)
        self.cancel_preview_button.setEnabled(can_apply)

    def invalidate_preview(self, *_args) -> None:
        self.set_preview("")
        self.previewInvalidated.emit()

    def set_spectrum(self, spectrum_id: str | None) -> None:
        self.current_spectrum_id = spectrum_id
        self.invalidate_preview()
        if spectrum_id is None:
            self._row_ids = []
            self._render([])
            self.setEnabled(False)
            return
        spectrum = self.controller._spectrum(spectrum_id)
        self.setEnabled(True)
        is_raman = spectrum.kind == SignalKind.RAMAN
        self.fit_peaks_checkbox.setEnabled(is_raman)
        if not is_raman:
            self.fit_peaks_checkbox.setChecked(False)
        self._row_ids = [uuid4().hex for _ in self.controller.bands(spectrum_id)]
        self._render(self.controller.bands(spectrum_id))

    def options(self) -> BandDetectionOptions:
        return BandDetectionOptions(**self.controls.parameters())

    def detect_preview(self) -> None:
        if self.current_spectrum_id is not None:
            self.detectRequested.emit()

    def apply_detected(self) -> None:
        if self.current_spectrum_id is not None and self.apply_detected_button.isEnabled():
            self.applyDetectedRequested.emit()

    def add_manual_band(self) -> None:
        if self.current_spectrum_id is not None:
            self.addRequested.emit()

    def delete_selected_band(self) -> None:
        row = self.table.currentRow()
        if self.current_spectrum_id is not None and row >= 0:
            self.deleteRequested.emit(row)

    def render_band_change(self, row, *, edited=False, error=None) -> None:
        if error is not None:
            self.error_label.setText(error)
            self._render(self.controller.bands(self.current_spectrum_id))
            return
        self.invalidate_preview()
        if not edited:
            if row is None:
                self._row_ids.append(uuid4().hex)
            else:
                self._row_ids.pop(row)
            self._render(self.controller.bands(self.current_spectrum_id))
        self.bandsChanged.emit()

    def _render(self, bands: list[SpectralBand]) -> None:
        self._updating = True
        try:
            self.table.setRowCount(len(bands))
            if len(self._row_ids) != len(bands):
                self._row_ids = [uuid4().hex for _ in bands]
            for row, band in enumerate(bands):
                for column, (_label, field, _numeric) in enumerate(self.COLUMNS):
                    item = QTableWidgetItem(str(getattr(band, field)))
                    item.setData(Qt.ItemDataRole.UserRole, self._row_ids[row])
                    self.table.setItem(row, column, item)
        finally:
            self._updating = False

    def _cell_changed(self, row: int, column: int) -> None:
        if self._updating or self.current_spectrum_id is None or not 0 <= row < len(self._row_ids):
            return
        _, field, _ = self.COLUMNS[column]
        item = self.table.item(row, column)
        self.editRequested.emit(row, field, item.text() if item is not None else "")

    def _selection_changed(self) -> None:
        if not self._updating and self.table.currentRow() >= 0:
            self.bandSelected.emit(self.table.currentRow())

    def select_band_row(self, index: int) -> None:
        if not 0 <= index < self.table.rowCount():
            return
        blocker = QSignalBlocker(self.table)
        self.table.selectRow(index)
        blocker.unblock()
