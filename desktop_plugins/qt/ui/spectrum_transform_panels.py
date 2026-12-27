from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from vibrational_finder.interface_model.processing import preview_parameters
from vibrational_finder.ui import language as i18n
from vibrational_finder.ui.processing_form import ProcessingForm
from vibrational_finder.ui.wrapping_layout import WrappingLayout


class TransformPanel(QWidget):
    previewRequested = Signal()
    applyRequested = Signal()
    cancelRequested = Signal()

    def __init__(self, section, unit: str = "cm-1", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("preprocessingPanel")
        self.error_label = QLabel()
        self.error_label.setObjectName("transformErrorLabel")
        self.error_label.setStyleSheet("color: #c62828;")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        self.controls = ProcessingForm(section)
        self._preview = None
        form = self.controls.layout
        if section.axis_unit:
            form.addRow(i18n.label("Axis unit"), QLabel(unit or "—"))
        for f in section.fields:
            if f.choices:
                self.controls.widgets[f.id].currentIndexChanged.connect(self.previewRequested)
        layout = QVBoxLayout(self)
        hint = i18n.label(section.hint)
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addLayout(form)
        layout.addWidget(self.error_label)
        layout.addLayout(self._button_row())
        if section.requires_preview:
            self.controls.on_change(self._update_preview_buttons)
            self._update_preview_buttons()

    def set_error(self, message: str) -> None:
        self.error_label.setText(message)
        self.error_label.setVisible(bool(message))

    def set_preview(self, preview) -> None:
        self._preview = preview
        self._update_preview_buttons()

    def _update_preview_buttons(self, *_):
        try:
            values = preview_parameters(self.controls.section, self.controls.parameters())
        except ValueError as exc:
            self._preview_button.setEnabled(False)
            self._apply_button.setEnabled(False)
            self.set_error(str(exc))
            return
        self._preview_button.setEnabled(True)
        matches = self._preview is not None and self._preview.parameters == values
        self._apply_button.setEnabled(matches)
        self.set_error(self._preview.message if matches else (
            i18n.tr("Preview again before applying.") if self._preview else ""
        ))

    def _button_row(self) -> WrappingLayout:
        preview = i18n.caption(QPushButton(), self.controls.section.action_label)
        cancel = i18n.caption(QPushButton(), "Cancel")
        apply = i18n.caption(QPushButton(), self.controls.section.apply_label) if (
            self.controls.section.requires_preview) else QPushButton("OK")
        self._preview_button, self._apply_button = preview, apply
        preview.clicked.connect(self.previewRequested)
        cancel.clicked.connect(self.cancelRequested)
        apply.clicked.connect(self.applyRequested)
        row = WrappingLayout()
        row.addWidget(preview)
        row.addWidget(cancel)
        row.addWidget(apply)
        return row
