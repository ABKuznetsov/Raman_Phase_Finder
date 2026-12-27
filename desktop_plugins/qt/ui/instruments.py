"""Edit presets or copy one into the next import."""
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel,
    QMessageBox, QPushButton, QVBoxLayout,
)

from vibrational_finder.instruments import LASERS, Instruments, acquisition
from vibrational_finder.interface_model.language import tr


class InstrumentDialog(QDialog):
    def __init__(self, parent, *, importing=False):
        super().__init__(parent)
        self.setWindowTitle(tr("Measurement settings" if importing else "Instrument settings"))
        self.setMinimumWidth(460)
        self.metadata = None
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        help_text = ("Applies to all selected spectra. Leave fields blank to keep file values."
                     if importing else "Enter a name and a default wavelength for quick selection during import.")
        layout.addWidget(QLabel(tr(help_text), wordWrap=True))
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        layout.addLayout(form)
        self.name = QComboBox()
        self.laser = QComboBox()
        for box in (self.name, self.laser):
            box.setEditable(True)
            box.setMinimumContentsLength(26)
            box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            box.editTextChanged.connect(box.setToolTip)
            box.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            box.lineEdit().setClearButtonEnabled(True)
        self.name.setCompleter(None)
        self.laser.setCompleter(None)
        self.name.lineEdit().setPlaceholderText(tr("Select or type a model"))
        self.laser.lineEdit().setPlaceholderText(tr("Optional wavelength"))
        self.laser.addItems(LASERS)
        self.laser.setCurrentIndex(-1)
        form.addRow(tr("Instrument"), self.name)
        form.addRow(tr("Excitation wavelength (nm)"), self.laser)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.save = QPushButton(tr("Save instrument"))
        self.remove = QPushButton(tr("Delete"))
        clear = QPushButton(tr("Clear fields"))
        for button in (self.save, self.remove, clear):
            button.setAutoDefault(False)
            row.addWidget(button)
        self.info = QLabel(wordWrap=True)
        layout.addWidget(self.info)
        buttons = QDialogButtonBox()
        if importing:
            buttons.addButton(tr("Import spectra"), QDialogButtonBox.ButtonRole.AcceptRole).setDefault(True)
        buttons.addButton(tr("Cancel" if importing else "Close"), QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.submit)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        try:
            self.store = Instruments()
        except ValueError as exc:
            self.info.setText(tr(str(exc)))
            self.save.setEnabled(False)
            self.remove.setEnabled(False)
        else:
            self.reload()
            self.name.activated.connect(self.select)
            self.name.editTextChanged.connect(self.edited)
            self.laser.editTextChanged.connect(self.edited)
            self.save.clicked.connect(self.persist)
            self.remove.clicked.connect(lambda: self.persist(True))
        clear.clicked.connect(self.clear_fields)

    def reload(self, name=""):
        self.name.clear()
        self.name.addItems(sorted(self.store.items, key=str.casefold))
        self.name.setCurrentIndex(self.name.findText(name))
        self.remove.setEnabled(name in self.store.items)

    def edited(self):
        self.info.clear()
        self.remove.setEnabled(self.name.currentText().strip() in self.store.items)

    def select(self, index):
        if index >= 0:
            self.laser.setEditText(self.store.items[self.name.itemText(index)])

    def clear_fields(self):
        self.name.setCurrentIndex(-1)
        self.name.clearEditText()
        self.laser.setCurrentIndex(-1)
        self.laser.clearEditText()
        self.name.setFocus()

    def persist(self, delete=False):
        name = self.name.currentText().strip()
        laser = self.laser.currentText()
        if delete or name in self.store.items:
            prompt = "Delete this saved instrument?" if delete else "Update this saved instrument?"
            if QMessageBox.question(self, tr("Instruments"), tr(prompt)) != QMessageBox.StandardButton.Yes:
                return
        try:
            self.store.change(name, None if delete else laser)
        except (ValueError, OSError) as exc:
            self.info.setText(tr(str(exc)))
            return
        self.reload("" if delete else name)
        self.laser.setEditText("" if delete else self.store.items[name])
        self.info.setText(tr("Instrument deleted." if delete else "Instrument saved."))

    def submit(self):
        try:
            self.metadata = acquisition(self.name.currentText(), self.laser.currentText())
        except ValueError as exc:
            self.info.setText(tr(str(exc)))
            return
        self.accept()


def import_settings(parent):
    dialog = InstrumentDialog(parent, importing=True)
    try:
        return dialog.metadata if dialog.exec() else None
    finally:
        dialog.deleteLater()
