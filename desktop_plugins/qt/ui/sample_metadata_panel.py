from __future__ import annotations

from vibrational_finder.interface_model.measurement import MEASUREMENT_FIELDS
from vibrational_finder.ui import language as i18n
from PySide6.QtCore import Signal
from PySide6.QtWidgets import QFormLayout, QLabel, QLineEdit, QPlainTextEdit, QVBoxLayout, QWidget


class SampleMetadataPanel(QWidget):
    metadataEdited = Signal(dict)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("sampleMetadataPanel")
        self._metadata: dict[str, str] = {}
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        self.sample_label = QLabel()
        i18n.value_label(self.sample_label, "", "No active spectrum")
        self.sample_label.setObjectName("sampleMetadataTitle")
        self.sample_label.setWordWrap(True)
        root.addWidget(self.sample_label)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self._edits: dict[str, QLineEdit] = {}
        for field in MEASUREMENT_FIELDS:
            if field.multiline:
                continue
            key, label = field.key, field.label
            edit = QLineEdit()
            edit.setObjectName(f"sample_{key}")
            edit.editingFinished.connect(self.commit)
            self._edits[key] = edit
            form.addRow(i18n.label(label), edit)
        self.orientation_edit = self._edits["orientation"]
        self.polarization_edit = self._edits["polarization"]
        self.instrument_edit = self._edits["instrument"]
        self.acquisition_edit = self._edits["acquisition"]
        self.laser_nm_edit = self._edits["laser_nm"]
        self.notes_edit = QPlainTextEdit()
        self.notes_edit.setObjectName("sample_notes")
        self.notes_edit.setMaximumHeight(110)
        self.notes_edit.textChanged.connect(self.commit)
        form.addRow(i18n.label(next(field.label for field in MEASUREMENT_FIELDS if field.multiline)), self.notes_edit)
        root.addLayout(form)
        root.addStretch(1)
        self.setEnabled(False)

    def set_measurement(self, view) -> None:
        self.set_metadata({field.key: field.value for field in view.fields}, spectrum_name=view.name)

    def set_metadata(self, metadata: dict[str, str], *, spectrum_name: str = "") -> None:
        self._metadata = {str(key): str(value) for key, value in metadata.items()}
        for key, edit in self._edits.items():
            blocked = edit.blockSignals(True)
            edit.setText(self._metadata.get(key, ""))
            edit.blockSignals(blocked)
        blocked = self.notes_edit.blockSignals(True)
        self.notes_edit.setPlainText(self._metadata.get("notes", ""))
        self.notes_edit.blockSignals(blocked)
        i18n.value_label(self.sample_label, spectrum_name, "Active spectrum")
        self.setEnabled(True)

    def clear(self) -> None:
        self._metadata = {}
        for edit in self._edits.values():
            edit.clear()
        blocked = self.notes_edit.blockSignals(True)
        self.notes_edit.clear()
        self.notes_edit.blockSignals(blocked)
        i18n.value_label(self.sample_label, "", "No active spectrum")
        self.setEnabled(False)

    def metadata(self) -> dict[str, str]:
        result = {key: edit.text().strip() for key, edit in self._edits.items()}
        result["notes"] = self.notes_edit.toPlainText().strip()
        return result

    def commit(self) -> None:
        metadata = self.metadata()
        self._metadata = dict(metadata)
        self.metadataEdited.emit(metadata)
