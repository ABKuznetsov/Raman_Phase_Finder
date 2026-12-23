"""The same Interface section and preview as the portable Tk desktop."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QMessageBox, QPushButton, QSlider, QSpinBox, QVBoxLayout, QWidget,
)

from vibrational_finder.apps.interface_settings import (
    InterfaceSettings, MAX_SCALE, MIN_SCALE, SCALE_LABELS, Scale,
)
from vibrational_finder.ui.language import standard_buttons, tr


class InterfaceDialog(QDialog):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setProperty("independentUiScale", True)
        self.model = InterfaceSettings()
        self.setWindowTitle(tr("Settings") + " · Raman")
        self.setMinimumWidth(580)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(12)
        title = QLabel(tr("Desktop interface"))
        title.setStyleSheet("font-size: 21px; font-weight: 600")
        layout.addWidget(title)

        card = QFrame()
        card.setFrameShape(QFrame.Shape.StyledPanel)
        fields = QGridLayout(card)
        fields.setContentsMargins(15, 14, 15, 14)
        fields.setSpacing(12)
        fields.setColumnStretch(1, 1)
        layout.addWidget(card)
        self.language = QComboBox()
        for label, key in self.model.languages.items():
            self.language.addItem(label, key)
        self.language.setCurrentIndex(self.language.findData(self.model.russian))
        self.frontend = QComboBox()
        for key, label in self.model.frontends.items():
            self.frontend.addItem(label, key)
        self.frontend.setCurrentIndex(self.frontend.findData(self.model.frontend))
        for row, label, box in ((0, "Language", self.language), (1, "Shell", self.frontend)):
            fields.addWidget(QLabel(tr(label)), row, 0)
            fields.addWidget(box, row, 1, 1, 2, Qt.AlignmentFlag.AlignRight)
            box.setMinimumWidth(176)
        note = QLabel(self.model.note(self.frontend.currentData()))
        note.setWordWrap(True)
        note.setProperty("uiRole", "muted")
        fields.addWidget(note, 2, 0, 1, 3)
        self.frontend.currentIndexChanged.connect(lambda: note.setText(self.model.note(self.frontend.currentData())))
        self.spins = {}
        self.sliders = {}
        for row, (key, label) in enumerate(SCALE_LABELS.items(), start=3):
            fields.addWidget(QLabel(tr(label)), row, 0)
            slider = self.sliders[key] = QSlider(Qt.Orientation.Horizontal)
            spin = self.spins[key] = QSpinBox()
            for widget in (slider, spin):
                widget.setRange(MIN_SCALE, MAX_SCALE)
                widget.setValue(getattr(self.model.scale, key))
            spin.setSuffix(" %")
            spin.setMinimumWidth(100)
            spin.valueChanged.connect(slider.setValue)
            slider.valueChanged.connect(spin.setValue)
            spin.valueChanged.connect(self.preview)
            fields.addWidget(slider, row, 1)
            fields.addWidget(spin, row, 2)
        reset = QPushButton(tr("Reset to 100%"))
        reset.setFlat(True)
        reset.setAutoDefault(False)
        reset.clicked.connect(self.reset)
        fields.addWidget(reset, 6, 1, 1, 2, Qt.AlignmentFlag.AlignRight)

        sample = QFrame()
        sample.setFrameShape(QFrame.Shape.StyledPanel)
        line = QHBoxLayout(sample)
        self.example = QLabel(tr("Example"))
        self.cell = QLabel("Si   ·   520.7 cm⁻¹   ·   14 820 a.u.")
        self.example_button = QPushButton(tr("Fit"))
        self.example_button.setAutoDefault(False)
        self.example_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.example_button.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        line.addWidget(self.example)
        line.addWidget(self.cell, 1)
        line.addWidget(self.example_button)
        layout.addWidget(sample)
        self.preview()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        standard_buttons(buttons)
        buttons.button(QDialogButtonBox.StandardButton.Save).setProperty("uiRole", "primary")
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def reset(self):
        for spin in self.spins.values():
            spin.setValue(100)

    def scale_values(self):
        return Scale(**{key: spin.value() for key, spin in self.spins.items()})

    def preview(self):
        scale = self.scale_values()
        self.example.setStyleSheet(f"font-size: {scale.pixels('text', 13)}px; font-weight: 600")
        self.cell.setStyleSheet(f"font-size: {scale.pixels('tables', 13)}px")
        self.example_button.setStyleSheet(f"padding: {scale.pixels('buttons', 6)}px {scale.pixels('buttons', 14)}px;"
                                         f"font-size: {scale.pixels('text', 13)}px")

    def save(self):
        try:
            notice = self.model.save(self.frontend.currentData(), self.language.currentData(), self.scale_values())
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, self.windowTitle(), str(exc))
            return
        parent = self.parentWidget()
        if parent is not None:
            parent.interface_scale = self.model.scale
            parent._applied_density = None
            parent._update_interface_scaling()
        if notice:
            QMessageBox.information(self, tr("Shell"), notice)
        self.accept()


def show_frontend_settings(parent: QWidget) -> None:
    dialog = InterfaceDialog(parent)
    try:
        dialog.exec()
    finally:
        dialog.deleteLater()
