"""Qt renderer for the shared Raman reference draft."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QTabWidget,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from vibrational_finder.interface_model.reference_authoring import (
    COLLECTION_ACTIONS, FORMS, TABS, ReferenceCardDraft, selected_source_ids, spectrum_file_pattern,
)
from vibrational_finder.ui import language as i18n


class _FieldsDialog(QDialog):
    def __init__(self, parent, draft, section, index, title):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(540, 490)
        values = draft.values(section, index)
        self._read = {}
        layout = QVBoxLayout(self)
        content = QWidget()
        form = QFormLayout(content)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        for field in FORMS[section]:
            value = values[field.key]
            options = draft.options(field)
            if field.kind in ("choice", "profile"):
                control = QComboBox()
                for key, label in options:
                    i18n.choice(control, label, key)
                if control.findData(value) < 0:
                    control.addItem(value, value)
                control.setCurrentIndex(control.findData(value))
                reader = control.currentData
            elif field.kind == "sources":
                control = QWidget()
                links = QVBoxLayout(control)
                links.setContentsMargins(0, 0, 0, 0)
                checks = {}
                for key, label in options:
                    checkbox = QCheckBox(label)
                    checkbox.setChecked(key in value)
                    links.addWidget(checkbox)
                    checks[key] = checkbox
                if not checks:
                    links.addWidget(i18n.label("Add sources on the Sources tab."))
                reader = lambda checks=checks, value=value: selected_source_ids(
                    value, tuple(key for key, box in checks.items() if box.isChecked()),
                )
            elif field.kind == "multiline":
                control = QPlainTextEdit(value)
                control.setFixedHeight(65)
                reader = control.toPlainText
            else:
                control = QLineEdit(value)
                reader = control.text
            control.setObjectName(field.key)
            self._read[field.key] = reader
            form.addRow(i18n.label(field.label), control)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        layout.addWidget(scroll)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        i18n.standard_buttons(buttons)

        def apply():
            try:
                draft.set_fields(section, index, {key: read() for key, read in self._read.items()})
            except ValueError as exc:
                QMessageBox.warning(self, i18n.tr("Invalid reference"), i18n.tr(str(exc)))
            else:
                self.accept()

        buttons.accepted.connect(apply)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class ReferenceCardEditorDialog(QDialog):
    def __init__(self, parent, draft: ReferenceCardDraft, *, save, reference_lane=None):
        super().__init__(parent)
        i18n.caption(self, "Edit reference" if draft.target else "Create reference", "setWindowTitle")
        self.resize(850, 520)
        self.draft = draft
        self._save = save
        self._reference_lane = reference_lane
        self.saved = None
        self.tables = {}
        self._controls = {}
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)

        card = QWidget()
        card_layout = QVBoxLayout(card)
        self.summary = QLabel()
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.summary.setWordWrap(True)
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        card_layout.addWidget(self.summary)
        details = i18n.caption(QPushButton(), "Edit details…")
        details.clicked.connect(lambda: self._form("card", None, details.text()))
        card_layout.addWidget(details, 0, Qt.AlignmentFlag.AlignLeft)
        card_layout.addStretch(1)
        self.tabs.addTab(card, "")
        i18n.caption(self.tabs, "Reference", "setTabText", 0)

        for section, title, headers in TABS:
            page = QWidget()
            page_layout = QVBoxLayout(page)
            controls = QHBoxLayout()
            self._controls[section] = {}
            for action, label in COLLECTION_ACTIONS[section]:
                button = i18n.caption(QPushButton(), label)
                button.clicked.connect(lambda _, s=section, a=action: self._act(s, a))
                self._controls[section][action] = button
                controls.addWidget(button)
            if section == "profiles":
                tools = i18n.caption(QPushButton(), "Profile and peak tools…")
                tools.clicked.connect(self._profile_tools)
                controls.addWidget(tools)
            controls.addStretch(1)
            page_layout.addLayout(controls)
            table = QTableWidget(0, len(headers))
            i18n.headers(table, headers)
            table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
            table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
            table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
            table.horizontalHeader().setStretchLastSection(True)
            table.itemSelectionChanged.connect(lambda s=section: self._selection(s))
            table.itemDoubleClicked.connect(lambda _, s=section: self._act(s, "edit"))
            self.tables[section] = table
            page_layout.addWidget(table, 1)
            self.tabs.addTab(page, "")
            i18n.caption(self.tabs, title, "setTabText", self.tabs.count() - 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        i18n.standard_buttons(buttons)
        buttons.accepted.connect(self._commit)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._refresh()

    def _selected(self, section):
        table = self.tables[section]
        return table.currentRow() if table.selectedItems() else None

    def _selection(self, section):
        for action in ("edit", "replace", "remove"):
            if action in self._controls[section]:
                self._controls[section][action].setEnabled(self._selected(section) is not None)

    def _refresh(self):
        values = self.draft.values("card")
        summary = (values["name"], values["formula"], values["notes"], ", ".join(values["source_ids"]))
        self.summary.setText("\n\n".join(filter(None, summary)) or i18n.tr("Add the phase name or formula."))
        for section, table in self.tables.items():
            selected = self._selected(section)
            rows = self.draft.rows(section)
            table.clearContents()
            table.setRowCount(len(rows))
            for i, row in enumerate(rows):
                for j, value in enumerate(row):
                    text = i18n.tr(str(value)) if value is not None and section == "sources" and j == 1 else (
                        "" if value is None else str(value)
                    )
                    table.setItem(i, j, QTableWidgetItem(text))
            if rows and selected is not None:
                table.selectRow(min(selected, len(rows) - 1))
            self._selection(section)

    def _form(self, section, index, title):
        dialog = _FieldsDialog(self, self.draft, section, index, title)
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self._refresh()
        finally:
            dialog.deleteLater()

    def _act(self, section, action):
        index = self._selected(section)
        if action in ("edit", "replace", "remove") and index is None:
            return
        if action in ("add", "edit"):
            self._form(section, index if action == "edit" else None, self._controls[section][action].text())
            return
        try:
            if action == "remove":
                self.draft.remove(section, index)
            else:
                path, _ = QFileDialog.getOpenFileName(self, i18n.tr("Attach Raman spectrum"), "",
                                                      f"{i18n.tr('Spectra')} ({spectrum_file_pattern()})")
                if not path:
                    return
                self.draft.attach_spectrum(path, index if action == "replace" else None)
            self._refresh()
        except (OSError, ValueError, ImportError) as exc:
            QMessageBox.warning(self, i18n.tr("Invalid reference"), i18n.tr(str(exc)))

    def _profile_tools(self):
        from vibrational_finder.ui.reference_editor import ReferenceEditorDialog

        # Keep the existing interactive Qt preprocessing and peak tools
        # available for any profile. Saving still goes through the shared draft.
        selected = self._selected("profiles")
        document = self.draft.profile_tools_document(selected)
        dialog = ReferenceEditorDialog(self, reference_lane=self._reference_lane, profile_tools=True)
        try:
            dialog.load_payload(document)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self.draft.apply_profile_tools(selected, dialog.payload())
                self._refresh()
        except (OSError, ValueError, ImportError, KeyError) as exc:
            QMessageBox.warning(self, i18n.tr("Invalid reference"), i18n.tr(str(exc)))
        finally:
            dialog.deleteLater()

    def _commit(self):
        try:
            self.saved = self._save(self.draft.payload(), self.draft.target)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, i18n.tr("Reference save failed"), i18n.tr(str(exc)))
            return
        self.accept()
