from __future__ import annotations

from uuid import uuid4

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from vibrational_finder.ui import language as i18n
from vibrational_finder.core.models import SignalKind
from vibrational_finder.band_controller import BandController
from vibrational_finder.band_detection import BandDetectionOptions
from vibrational_finder.interface_model.bands import BAND_COLUMNS
from vibrational_finder.models import SpectralBand
from vibrational_finder.plugin_api.background import MethodRef
from vibrational_finder.plugin_host.background_releases import BackgroundMethodSpec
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

    def __init__(self, controller: BandController, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self.current_spectrum_id: str | None = None
        self._row_ids: list[str] = []
        self._updating = False
        self._external_methods: dict[MethodRef, BackgroundMethodSpec] = {}
        self.method_combo = QComboBox()
        i18n.choice(self.method_combo, "Built-in band detection", "builtin")
        self._external = NumericalMethodFields()

        self.prominence_spin = QDoubleSpinBox()
        self.prominence_spin.setRange(0.0, 1.0)
        self.prominence_spin.setDecimals(4)
        self.prominence_spin.setValue(0.05)
        self.distance_spin = QDoubleSpinBox()
        self.distance_spin.setRange(0.0, 10000.0)
        self.distance_spin.setValue(8.0)
        self.width_spin = QDoubleSpinBox()
        self.width_spin.setRange(0.0, 10000.0)
        self.max_bands_spin = QSpinBox()
        self.max_bands_spin.setRange(1, 1000)
        self.max_bands_spin.setValue(80)
        self.direction_combo = QComboBox()
        for label, value in (("Auto", "auto"), ("Positive bands", "positive"), ("Negative bands", "negative")):
            i18n.choice(self.direction_combo, label, value)
        self.backend_combo = QComboBox()
        for label, value in (("Auto", "auto"), ("SciPy", "scipy"), ("Ramanchada2", "ramanchada2")):
            i18n.choice(self.backend_combo, label, value)
        self.fit_peaks_checkbox = i18n.caption(QCheckBox(), "Fit Raman peak profiles")

        form = self._builtin_form = QFormLayout()
        form.addRow(i18n.label("Minimum prominence"), self.prominence_spin)
        form.addRow(i18n.label("Minimum distance, cm⁻¹"), self.distance_spin)
        form.addRow(i18n.label("Minimum width, cm⁻¹"), self.width_spin)
        form.addRow(i18n.label("Maximum bands"), self.max_bands_spin)
        form.addRow(i18n.label("Direction"), self.direction_combo)
        form.addRow(i18n.label("Backend"), self.backend_combo)
        form.addRow(self.fit_peaks_checkbox)

        self.detect_button = i18n.caption(QPushButton(), "Detect bands")
        self.apply_detected_button = i18n.caption(QPushButton(), "Apply detected")
        self.apply_detected_button.setEnabled(False)
        self.add_button = i18n.caption(QPushButton(), "Add manual band")
        self.delete_button = i18n.caption(QPushButton(), "Delete selected")
        self.detect_button.clicked.connect(self.detect_preview)
        self.apply_detected_button.clicked.connect(self.apply_detected)
        self.add_button.clicked.connect(self.add_manual_band)
        self.delete_button.clicked.connect(self.delete_selected_band)
        buttons = QHBoxLayout()
        for button in (self.detect_button, self.apply_detected_button, self.add_button, self.delete_button):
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
        for field in (self.prominence_spin, self.distance_spin, self.width_spin, self.max_bands_spin):
            field.valueChanged.connect(self.invalidate_preview)
        for field in (self.direction_combo, self.backend_combo):
            field.currentIndexChanged.connect(self.invalidate_preview)
        self.fit_peaks_checkbox.toggled.connect(self.invalidate_preview)

    def set_methods(self, methods: tuple[BackgroundMethodSpec, ...]) -> None:
        previous = self.external_method()
        self._external_methods = {spec.method: spec for spec in methods}
        refresh_method_choices(self.method_combo, 1, methods)
        self._show_method_fields()
        if self.external_method() != previous:
            self.invalidate_preview()

    def external_method(self) -> BackgroundMethodSpec | None:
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
        for field in (self.prominence_spin, self.distance_spin, self.width_spin, self.max_bands_spin,
                      self.direction_combo, self.backend_combo, self.fit_peaks_checkbox):
            self._builtin_form.setRowVisible(field, spec is None)
        self._external.select(spec)

    def _method_changed(self, _index: int) -> None:
        self._show_method_fields()
        self.invalidate_preview()

    def set_preview(self, message: str, *, can_apply: bool = False, error: bool = False) -> None:
        i18n.caption(self.pending_label, "" if error else message)
        self.error_label.setText(message if error else "")
        self.apply_detected_button.setEnabled(can_apply)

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
        return BandDetectionOptions(
            min_prominence=float(self.prominence_spin.value()),
            min_distance_cm1=float(self.distance_spin.value()),
            min_width_cm1=float(self.width_spin.value()),
            max_bands=int(self.max_bands_spin.value()),
            direction=str(self.direction_combo.currentData()),
            backend=str(self.backend_combo.currentData()),
            fit_peaks=bool(self.fit_peaks_checkbox.isChecked()),
        )

    def detect_preview(self) -> None:
        if self.current_spectrum_id is not None:
            self.detectRequested.emit()

    def apply_detected(self) -> None:
        if self.current_spectrum_id is not None and self.apply_detected_button.isEnabled():
            self.applyDetectedRequested.emit()

    def store_detected(self, spectrum_id: str, bands: list[SpectralBand]) -> None:
        if spectrum_id != self.current_spectrum_id:
            raise ValueError("The active spectrum changed.")
        self.controller.replace_detected(spectrum_id, bands)
        self.set_spectrum(spectrum_id)
        self.bandsChanged.emit()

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
