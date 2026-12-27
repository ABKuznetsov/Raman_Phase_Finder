"""Qt renderer for the shared Raman reference draft."""

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QPainter, QPen, QPolygonF, QColor
from PySide6.QtWidgets import (
    QApplication, QFrame, QStackedWidget, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QTabWidget,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from vibrational_finder.interface_model.reference_authoring import (
    COLLECTION_ACTIONS, FORMS, TABS, ReferenceCardDraft, selected_source_ids, spectrum_file_pattern,
)
from vibrational_finder.interface_model.reference_guide import (
    INSTRUCTIONS, METHODS, PAGES, PROMPT, ReferenceGuide, guide_error, read_reply, save_template,
)
from vibrational_finder.ui import language as i18n


def _text(text, *, title=False):
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setText(text)
    label.setWordWrap(True)
    if title:
        font = label.font()
        font.setPointSize(15)
        font.setBold(True)
        label.setFont(font)
    return label


class _Plot(QWidget):
    data = None

    def paintEvent(self, event):
        if not self.data:
            return
        paths, labels = self.data.drawing(self.width(), self.height())
        with QPainter(self) as painter:
            painter.fillRect(self.rect(), QColor("white"))
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            for color, points in paths:
                painter.setPen(QPen(QColor(color), 1.5))
                painter.drawPolyline(QPolygonF([QPointF(x, y) for x, y in points]))
            painter.setPen(QColor("#263340"))
            metrics = painter.fontMetrics()
            for x, y, text in labels:
                painter.drawText(QPointF(x - metrics.horizontalAdvance(text)/2, y + metrics.ascent()/2), text)


def _fields(draft, fields, values):
    readers = {}
    content = QWidget()
    form = QFormLayout(content)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    for field in fields:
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
                checkbox = QCheckBox(label[:75].replace("&", "&&"))
                checkbox.setChecked(key in value)
                links.addWidget(checkbox)
                checks[key] = checkbox
            if not checks:
                links.addWidget(i18n.label("Add a source first."))
            reader = lambda checks=checks, value=value: selected_source_ids(
                value, tuple(key for key, box in checks.items() if box.isChecked()),
            )
        elif field.kind == "multiline":
            control = QPlainTextEdit(value)
            control.setFixedHeight(65)
            reader = control.toPlainText
        else:
            control = QLineEdit(value)
            if field.key in {"name", "formula", "alternative_name", "mode", "symmetry", "assignment", "x_unit", "y_unit"}:
                from .label_input import enable_indices
                enable_indices(control)
            reader = control.text
        control.setObjectName(field.key)
        readers[field.key] = reader
        form.addRow(i18n.label(field.label), control)
    scroll = QScrollArea()
    scroll.setObjectName("processingScroll")
    scroll.viewport().setObjectName("processingViewport")
    content.setObjectName("processingBody")
    scroll.setWidgetResizable(True)
    scroll.setWidget(content)
    return scroll, readers


class _FieldsDialog(QDialog):
    def __init__(self, parent, draft, section, index, title):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(540, 490)
        layout = QVBoxLayout(self)
        scroll, self._read = _fields(draft, FORMS[section], draft.values(section, index))
        layout.addWidget(scroll)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        i18n.standard_buttons(buttons)

        def apply():
            try:
                draft.set_fields(section, index, {key: read() for key, read in self._read.items()})
            except ValueError as exc:
                QMessageBox.warning(self, i18n.tr("Invalid reference"), guide_error(exc, i18n.tr))
            else:
                self.accept()

        buttons.accepted.connect(apply)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class ReferenceCardEditorDialog(QDialog):
    def __init__(self, parent, draft: ReferenceCardDraft, *, save, reference_lane=None):
        super().__init__(parent)
        i18n.caption(self, "Edit reference" if draft.target else "Create reference", "setWindowTitle")
        self.guide = None if draft.target else ReferenceGuide(draft)
        self.resize(880, 610 if self.guide else 520)
        self.draft = draft
        self._save = save
        self._reference_lane = reference_lane
        self.saved = None
        self.tables = {}
        self._controls = {}
        layout = QVBoxLayout(self)
        if self.guide:
            self._build_guide(layout)
        else:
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
            if self.guide:
                if section == "sources":
                    page.setFixedHeight(160)
                self.pages["conditions" if section == "sources" else section].addWidget(page)
            else:
                self.tabs.addTab(page, "")
                i18n.caption(self.tabs, title, "setTabText", self.tabs.count() - 1)
        if self.guide:
            self._show_step()
        else:
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
            i18n.standard_buttons(buttons)
            buttons.accepted.connect(self._commit)
            buttons.rejected.connect(self.reject)
            layout.addWidget(buttons)
            self._refresh()

    def _build_guide(self, layout):
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(9)
        self.progress = _text("")
        self.heading = _text("", title=True)
        self.hint = _text("")
        layout.addWidget(self.progress)
        layout.addWidget(self.heading)
        layout.addWidget(self.hint)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)
        self.pages = {}
        self._read = {}
        self.form = None
        for key in PAGES:
            page = QWidget()
            box = QVBoxLayout(page)
            box.setContentsMargins(0, 6, 0, 6)
            box.setSpacing(10)
            self.stack.addWidget(page)
            self.pages[key] = box
        choices = QHBoxLayout()
        choices.setSpacing(14)
        self.pages["choice"].addLayout(choices)
        for method, title, help_text, action in METHODS:
            card = QFrame()
            card.setProperty("databaseGroup", True)
            body = QVBoxLayout(card)
            body.setContentsMargins(20, 22, 20, 20)
            body.addStretch()
            body.addWidget(_text(i18n.tr(title), title=True))
            body.addSpacing(5)
            body.addWidget(_text(i18n.tr(help_text)))
            body.addStretch()
            choose = QPushButton(i18n.tr(action))
            choose.setProperty("uiRole", "primary")
            choose.setObjectName(method)
            choose.clicked.connect(lambda _, key=method: self._choose(key))
            body.addWidget(choose)
            choices.addWidget(card, 1)

        box = self.pages["instructions"]
        for number, line in enumerate(INSTRUCTIONS, 1):
            box.addWidget(_text(f"{number}.   {i18n.tr(line)}"))
            row = QHBoxLayout()
            if number == 1:
                for ext in ("json", "txt"):
                    save = QPushButton(i18n.tr("Save template") + " · " + ext.upper())
                    save.clicked.connect(lambda _, suffix=ext: self._template(suffix))
                    row.addWidget(save)
            elif number == 2:
                prompt = QPlainTextEdit(i18n.tr(PROMPT))
                prompt.setReadOnly(True)
                box.addWidget(prompt, 1)
                copy = QPushButton(i18n.tr("Copy request"))
                copy.clicked.connect(lambda: QApplication.clipboard().setText(i18n.tr(PROMPT)))
                row.addWidget(copy)
            else:
                break
            row.addStretch()
            box.addLayout(row)

        box = self.pages["answer"]
        row = QHBoxLayout()
        open_file = QPushButton(i18n.tr("Open JSON or TXT…"))
        open_file.clicked.connect(self._open_reply)
        row.addWidget(open_file)
        paste = QPushButton(i18n.tr("Paste from clipboard"))
        paste.clicked.connect(lambda: self.reply.setPlainText(QApplication.clipboard().text()))
        row.addWidget(paste)
        row.addStretch()
        box.addLayout(row)
        self.reply = QPlainTextEdit()
        self.reply.setPlaceholderText(i18n.tr("Paste the complete JSON here"))
        box.addWidget(self.reply, 1)

        box = self.pages["review"]
        self.summary = _text("")
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box.addWidget(self.summary)
        self.profiles = QComboBox()
        box.addWidget(self.profiles)
        self.plot = _Plot()
        self.profiles.currentIndexChanged.connect(self._show_plot)
        box.addWidget(self.plot, 1)
        self.message = _text("")
        layout.addWidget(self.message)
        footer = QHBoxLayout()
        cancel = QPushButton(i18n.tr("Cancel"))
        cancel.clicked.connect(self.reject)
        footer.addWidget(cancel)
        footer.addStretch()
        self.back_button = QPushButton(i18n.tr("Back"))
        self.back_button.clicked.connect(self._back)
        footer.addWidget(self.back_button)
        self.next_button = QPushButton()
        self.next_button.setProperty("uiRole", "primary")
        self.next_button.clicked.connect(self._next)
        footer.addWidget(self.next_button)
        layout.addLayout(footer)

    def _show_plot(self, index):
        if index >= 0 and self.guide.preview:
            self.plot.data = self.guide.preview.plot(index, i18n.tr)
            self.plot.update()

    def _template(self, suffix):
        path, _ = QFileDialog.getSaveFileName(self, i18n.tr("Save template"), "raman-template." + suffix,
                                               f"{suffix.upper()} (*.{suffix})")
        if path:
            try:
                save_template(path)
                self.message.setText(i18n.tr("Template saved."))
            except (OSError, ValueError) as exc:
                self.message.setText(i18n.tr(str(exc)))

    def _open_reply(self):
        path, _ = QFileDialog.getOpenFileName(self, i18n.tr("Open JSON or TXT…"), "", "JSON / TXT (*.json *.txt)")
        if path:
            try:
                self.reply.setPlainText(read_reply(path))
                self.message.clear()
            except (OSError, ValueError) as exc:
                self.message.setText(i18n.tr(str(exc)))

    def _choose(self, method):
        self.guide.choose(method)
        self._show_step()

    def _back(self):
        self.guide.back({k: get() for k, get in self._read.items()})
        self._show_step()

    def _next(self):
        guide = self.guide
        if guide.page == "review":
            self._commit()
            return
        reply = self.reply.toPlainText() if guide.page == "answer" else ""
        if guide.page == "answer" and guide.replaces_reply(reply):
            if QMessageBox.question(self, self.windowTitle(), i18n.tr("Replace your reviewed AI draft with this reply?"),
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
        try:
            guide.advance({k: get() for k, get in self._read.items()}, reply=reply)
        except ValueError as exc:
            self.message.setText(guide_error(exc, i18n.tr))
            return
        self._show_step()

    def _show_step(self):
        guide = self.guide
        key = guide.page
        self.message.clear()
        self.draft = guide.draft
        progress, heading, hint = guide.heading(i18n.tr)
        self.progress.setText(progress)
        self.progress.setVisible(bool(progress))
        self.heading.setText(heading)
        self.hint.setText(hint)
        self.back_button.setVisible(key != "choice")
        self.next_button.setVisible(key != "choice")
        self.next_button.setText(i18n.tr(guide.next_label))
        self._read = {}
        if self.form:
            self.form.setParent(None)
            self.form.deleteLater()
            self.form = None
        if guide.fields:
            self.form, self._read = _fields(self.draft, guide.fields, guide.values)
            self.pages[key].addWidget(self.form, 1)
        if key == "review":
            self.summary.setText(guide.preview.summary(i18n.tr))
            self.profiles.clear()
            self.profiles.addItems(guide.preview.choices(i18n.tr))
        if self.draft:
            self._refresh()
        self.stack.setCurrentWidget(self.pages[key].parentWidget())
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)


    def _selected(self, section):
        table = self.tables[section]
        return table.currentRow() if table.selectedItems() else None

    def _selection(self, section):
        for action in ("edit", "replace", "remove"):
            if action in self._controls[section]:
                self._controls[section][action].setEnabled(self._selected(section) is not None)

    def _refresh(self):
        if not self.guide:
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
                if self.guide and section == "sources" and index is None:
                    self.guide.add_source_link()
                self._updated(section)
        finally:
            dialog.deleteLater()

    def _updated(self, section):
        if self.guide and section == "sources":
            self._show_step()
        else:
            self._refresh()

    def _act(self, section, action):
        if self.guide and section == "sources":
            self.guide.remember({k: get() for k, get in self._read.items()})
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
            self._updated(section)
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
            self.saved = self._save(self.guide.result() if self.guide else self.draft.payload(), self.draft.target)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, i18n.tr("Reference save failed"), i18n.tr(str(exc)))
            return
        self.accept()
