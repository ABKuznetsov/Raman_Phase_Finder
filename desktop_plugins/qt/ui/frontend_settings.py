"""Qt controls for the shared program settings contract."""
from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, QSize, QTimer, qVersion
from PySide6.QtGui import QIcon, QPixmap, QPainter, QFont, QColor, QKeySequence
from PySide6.QtWidgets import (
    QColorDialog, QDoubleSpinBox, QHeaderView, QCheckBox, QLineEdit, QListWidget, QListWidgetItem, QScrollArea,
    QStackedWidget, QTableWidget, QTableWidgetItem, QTabWidget,
    QComboBox, QDialog, QDialogButtonBox, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QMessageBox, QPushButton, QSlider, QSpinBox, QVBoxLayout, QWidget, QStyle,
)

from vibrational_finder.apps.program_settings import ProgramSettings, Access, ERRORS, storage, shortcuts, ACTIONS
from vibrational_finder.apps.interface_settings import (
    MAX_SCALE, MIN_SCALE, SCALE_LABELS, Scale,
)
from vibrational_finder.ui.language import standard_buttons, tr
from vibrational_finder.ui.theme import is_dark_theme, theme_colors
from vibrational_finder.instruments import LASERS


class ShortcutEdit(QLineEdit):
    def __init__(self):
        super().__init__()
        self.setReadOnly(True)
        self.setPlaceholderText("—")
        clear = self.addAction(self.style().standardIcon(QStyle.StandardPixmap.SP_LineEditClearButton),
                               QLineEdit.ActionPosition.TrailingPosition)
        clear.triggered.connect(lambda: self.set_sequence(""))

    def set_sequence(self, value):
        self.record(value)
        self.setText(shortcuts.display(value))

    def keyPressEvent(self, event):
        key = event.key()
        if key == Qt.Key.Key_Escape:
            return super().keyPressEvent(event)
        if key in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete):
            return self.set_sequence("")
        mods = event.modifiers()
        name = "Space" if key == Qt.Key.Key_Space else QKeySequence(key).toString()
        if 65 <= event.nativeVirtualKey() <= 90 and len(name) == 1 and not name.isascii():
            name = chr(event.nativeVirtualKey())
        value = shortcuts.stroke(name, ctrl=bool(mods & Qt.KeyboardModifier.ControlModifier),
                                 alt=bool(mods & Qt.KeyboardModifier.AltModifier),
                                 shift=bool(mods & Qt.KeyboardModifier.ShiftModifier))
        if value:
            self.set_sequence(value)


class InterfaceDialog(QDialog):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setProperty("independentUiScale", True)
        colors = theme_colors(getattr(parent, "_dark_theme", is_dark_theme(self)))
        self.setStyleSheet(
            "QWidget[settingsBody=true] { background: " + colors["bg"] + "; }"
            "QFrame[settingsCard=true] { background: " + colors["panel"] + "; border: 1px solid "
            + colors["button_border"] + "; border-radius: 8px; }"
        )
        self.model = ProgramSettings(parent.project.ui.plot_view_settings, parent.presentation.menus)
        self.setWindowTitle(tr("Program settings") + " · Raman Phase Finder")
        self.next_command = None
        self._build()

    def _build(self):
        self.resize(925, 644)
        self.setMinimumSize(720, 460)
        outer = QVBoxLayout(self)
        body = QHBoxLayout()
        outer.addLayout(body, 1)
        sidebar = QFrame()
        sidebar.setProperty("settingsCard", True)
        sidebar.setFrameShape(QFrame.Shape.StyledPanel)
        sidebar.setFixedWidth(212)
        left = QVBoxLayout(sidebar)
        body.addWidget(sidebar)
        self.search = QLineEdit(placeholderText=tr("Find settings"))
        self.search.setClearButtonEnabled(True)
        left.addWidget(self.search)
        self.nav = QListWidget()
        self.nav.setFrameShape(QFrame.Shape.NoFrame)
        self.nav.setIconSize(QSize(23, 23))
        self.nav.setStyleSheet("QListWidget{background:transparent;border:0} QListWidget::item{padding:5px;border-radius:5px}"
                               "QListWidget::item:selected{background:#ac2849;color:white}")
        for page in self.model.pages:
            icon = QPixmap(24, 24)
            icon.fill(Qt.GlobalColor.transparent)
            painter = QPainter(icon)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setBrush(QColor(page.color))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(0, 0, 24, 24, 5, 5)
            painter.setFont(QFont("Segoe UI Symbol", 12))
            painter.setPen(QColor("white"))
            painter.drawText(icon.rect(), Qt.AlignmentFlag.AlignCenter, page.symbol)
            painter.end()
            item = QListWidgetItem(QIcon(icon), tr(page.title), self.nav)
            item.setSizeHint(QSize(170, 39))
        left.addWidget(self.nav)
        right = QVBoxLayout()
        body.addLayout(right, 1)
        self.heading = QLabel()
        self.heading.setStyleSheet("font-size:21px;font-weight:600;padding:5px")
        right.addWidget(self.heading)
        self.stack = QStackedWidget()
        self.scrolls = {}
        for page in self.model.pages:
            area = QScrollArea()
            area.setProperty("settingsBody", True)
            area.viewport().setProperty("settingsBody", True)
            area.setWidgetResizable(True)
            area.setFrameShape(QFrame.Shape.NoFrame)
            area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.stack.addWidget(area)
            self.scrolls[page.id] = area
        right.addWidget(self.stack, 1)
        self.search.textChanged.connect(self._filter)
        self.nav.currentRowChanged.connect(self._open)
        self.nav.setCurrentRow(0)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        standard_buttons(self.buttons)
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setProperty("uiRole", "primary")
        self.buttons.accepted.connect(self.save)
        self.buttons.rejected.connect(self.reject)
        outer.addWidget(self.buttons)

    def _filter(self, text):
        current = self.nav.currentRow()
        matches, selected = self.model.filter_pages(text, self.model.pages[current].id if current >= 0 else None)
        for i, page in enumerate(self.model.pages):
            self.nav.item(i).setHidden(page not in matches)
        self.nav.setCurrentRow(self.model.pages.index(selected) if selected else -1)
        if selected and selected.id == "plot":
            self._select_plot_group()

    def _open(self, index):
        self.stack.setVisible(index >= 0)
        if index < 0:
            self.heading.setText(tr("No settings found"))
            return
        page = self.model.pages[index]
        self.heading.setText(tr(page.title))
        self.stack.setCurrentIndex(index)
        area = self.scrolls[page.id]
        if area.widget() is not None:
            if page.id == "plot":
                self._select_plot_group()
            return
        content = QWidget()
        content.setProperty("settingsBody", True)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(5, 4, 8, 8)
        layout.setSpacing(12)
        area.setWidget(content)
        if page.hint:
            layout.addWidget(self._note(tr(page.hint)))
        if page.id in self.model.fields:
            self._fields(layout, page.id)
        else:
            getattr(self, "_" + page.id)(layout)
        if page.id != "shortcuts":
            layout.addStretch()

    @staticmethod
    def _note(text):
        label = QLabel()
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setText(text)
        label.setWordWrap(True)
        label.setProperty("uiRole", "muted")
        return label

    @staticmethod
    def _button(layout, label, action):
        button = QPushButton(tr(label))
        button.setAutoDefault(False)
        button.clicked.connect(lambda: action())
        layout.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
        return button

    @staticmethod
    def _card(layout):
        frame = QFrame()
        frame.setProperty("settingsCard", True)
        frame.setFrameShape(QFrame.Shape.StyledPanel)
        grid = QGridLayout(frame)
        grid.setContentsMargins(14, 14, 14, 14)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(10)
        grid.setColumnStretch(1, 1)
        layout.addWidget(frame)
        return grid

    def _select_plot_group(self):
        group = self.model.plot_group(self.search.text())
        if group:
            self.plot_groups.setCurrentIndex(self.plot_groups.findData(group))

    def eventFilter(self, widget, event):
        # Scrolling a settings page should not silently change a value under the cursor.
        if event.type() == QEvent.Type.Wheel and isinstance(widget, (QComboBox, QSpinBox, QDoubleSpinBox)):
            event.ignore()
            return True
        return super().eventFilter(widget, event)

    def _fields(self, layout, page):
        values = self.model.values[page]
        specs = self.model.fields[page]
        resets = []
        if page == "plot":
            self.plot_groups = QComboBox()
            self.plot_groups.setAccessibleName(tr("Graph section"))
            self.plot_groups.installEventFilter(self)
            layout.addWidget(self.plot_groups)
            cards = []
            plot_controls = {}
        for group in dict.fromkeys(f.group for f in specs):
            if group and page != "plot":
                layout.addWidget(QLabel(tr(group)))
            grid = self._card(layout)
            if page == "plot":
                self.plot_groups.addItem(tr(group), group)
                cards.append(grid.parentWidget())
            for row, f in enumerate(f for f in specs if f.group == group):
                key = f.key
                field_widget = None
                if f.choices:
                    control = QComboBox()
                    control.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
                    for value, label in f.choices:
                        control.addItem(tr(label), str(value))
                    control.setCurrentIndex(control.findData(str(values[key])))
                    control.currentIndexChanged.connect(lambda _, c=control, k=key: values.update({k: c.currentData()}))
                    resets.append(lambda c=control, d=f.default: c.setCurrentIndex(c.findData(str(d))))
                elif f.bounds:
                    control = QSpinBox() if isinstance(f.default, int) else QDoubleSpinBox()
                    if key.endswith("_tick_spacing"):
                        control.setDecimals(4)
                        control.setSpecialValueText(tr("Auto"))
                    control.setRange(*f.bounds[:2])
                    control.setSingleStep(f.bounds[2])
                    control.setValue(values[key])
                    control.valueChanged.connect(lambda value, k=key: values.update({k: value}))
                    resets.append(lambda c=control, d=f.default: c.setValue(d))
                elif isinstance(f.default, str):
                    control = QLineEdit(values[key])
                    control.textChanged.connect(lambda text, k=key: values.update({k: text}))
                    resets.append(lambda c=control, d=f.default: c.setText(d))
                    if f.color:
                        field_widget = QWidget()
                        pair = QHBoxLayout(field_widget)
                        pair.setContentsMargins(0, 0, 0, 0)
                        pair.addWidget(control, 1)
                        self._button(pair, "Color", lambda c=control: self._color(c))
                else:
                    control = QCheckBox()
                    control.setChecked(values[key])
                    control.toggled.connect(lambda value, k=key: values.update({k: value}))
                    resets.append(lambda c=control, d=f.default: c.setChecked(d))
                control.setObjectName(page + "." + key)
                control.setAccessibleName(tr(f.label))
                if page == "plot":
                    plot_controls[key] = control
                    control.installEventFilter(self)
                grid.addWidget(QLabel(tr(f.label)), row, 0)
                grid.addWidget(field_widget or control, row, 1)
        if page == "plot":
            def ratio():
                for key in ("custom_aspect_width", "custom_aspect_height"):
                    plot_controls[key].setEnabled(values["aspect_mode"] == "Custom")
            plot_controls["aspect_mode"].currentIndexChanged.connect(ratio)
            ratio()
            def select(index):
                for i, frame in enumerate(cards):
                    frame.setVisible(i == index)
                self.scrolls["plot"].verticalScrollBar().setValue(0)
            self.plot_groups.currentIndexChanged.connect(select)
            select(0)
            self._select_plot_group()
        def reset_fields():
            self.model.reset_page(page)
            for reset in resets:
                reset()
        self._button(layout, "Reset all graph settings" if page == "plot" else "Restore defaults", reset_fields)
        if page in ACTIONS:
            self._action(layout, page)

    def _color(self, control):
        initial = QColor(control.text())
        color = QColorDialog.getColor(initial if initial.isValid() else QColor("#d81b60"), self)
        if color.isValid():
            control.setText(color.name())

    def _instruments(self, layout):
        try:
            draft = self.model.instruments()
        except ValueError as exc:
            layout.addWidget(self._note(tr(str(exc))))
            return
        grid = self._card(layout)
        grid.setColumnStretch(0, 2)
        grid.addWidget(QLabel(tr("Instrument")), 0, 0)
        grid.addWidget(QLabel(tr("Excitation wavelength (nm)")), 0, 1)

        def add(row):
            name = QLineEdit(row.name)
            name.setPlaceholderText(tr("Instrument name"))
            name.setAccessibleName(tr("Instrument"))
            name.textChanged.connect(lambda text: setattr(row, "name", text))
            laser = QComboBox()
            laser.setEditable(True)
            laser.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            laser.setCompleter(None)
            laser.installEventFilter(self)
            laser.addItems(("", *LASERS))
            laser.setEditText(row.laser)
            laser.setAccessibleName(tr("Excitation wavelength (nm)"))
            laser.editTextChanged.connect(lambda text: setattr(row, "laser", text))
            delete = QPushButton(tr("Delete"))
            delete.setAutoDefault(False)
            line = grid.rowCount()
            def remove():
                draft.rows.remove(row)
                for widget in (name, laser, delete):
                    grid.removeWidget(widget)
                    widget.deleteLater()
            delete.clicked.connect(remove)
            for col, widget in enumerate((name, laser, delete)):
                grid.addWidget(widget, line, col)
            return name

        for row in draft.rows:
            add(row)
        self._button(layout, "Add instrument", lambda: add(draft.add()).setFocus())

    def _action(self, layout, page):
        label, command = ACTIONS[page]
        self._button(layout, label, lambda: self._launch(command))

    def _launch(self, command):
        self.next_command = command
        if not self.save():
            self.next_command = None

    def _about(self, layout):
        grid = self._card(layout)
        for i, (name, value) in enumerate(self.model.versions("Qt", qVersion())):
            grid.addWidget(QLabel(tr(name)), i, 0)
            grid.addWidget(QLabel(value), i, 1, Qt.AlignmentFlag.AlignRight)
        layout.addWidget(self._note(tr("Raman spectra, band analysis and phase identification.")))
        self._button(layout, "Libraries and file formats", lambda: QMessageBox.information(
            self, tr("Libraries and file formats"), self.model.libraries()))
        self._action(layout, "permissions")

    def _permissions(self, layout):
        try:
            plugins = self.model.plugins()
        except ERRORS as exc:
            layout.addWidget(self._note(str(exc)))
            return
        box = QComboBox()
        box.addItems(list(plugins))
        layout.addWidget(box)
        container = QVBoxLayout()
        layout.addLayout(container)

        def select(index):
            while container.count():
                container.takeAt(0).widget().deleteLater()
            entry = list(plugins.values())[index]
            if not isinstance(entry, Access):
                container.addWidget(self._note(entry))
                return
            container.addWidget(self._note(f"{entry.info.name} · {entry.info.author}\n{entry.info.identity.digest}"))
            if entry.notice:
                container.addWidget(self._note(entry.notice))
            checks = []
            for key, label in entry.labels.items():
                check = QCheckBox(label.replace("&", "&&"))
                check.setChecked(entry.values[key])
                check.toggled.connect(lambda value, k=key: entry.values.update({k: value}))
                checks.append(check)
                container.addWidget(check)
            self._button(container, "Clear all permissions", lambda: [check.setChecked(False) for check in checks])
        box.currentIndexChanged.connect(select)
        select(0)
        self._action(layout, "permissions")

    def _shortcuts(self, layout):
        tabs = QTabWidget()
        layout.addWidget(tabs, 1)
        editors = {}
        for processing, title in ((True, "Processing commands"), (False, "Menu commands")):
            page = QWidget()
            tabs.addTab(page, tr(title))
            panel = QVBoxLayout(page)
            query = QLineEdit(placeholderText=tr("Find a command or shortcut"))
            query.setClearButtonEnabled(True)
            panel.addWidget(query)
            rows = [item for item in self.model.commands if item.processing == processing]
            table = QTableWidget(len(rows), 3)
            table.setHorizontalHeaderLabels([tr(k) for k in ("Section", "Command", "Shortcut")])
            table.verticalHeader().hide()
            table.verticalHeader().setDefaultSectionSize(38)
            table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
            table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
            table.setColumnWidth(0, 115)
            table.setColumnWidth(2, 170)
            table.setMinimumHeight(205)
            panel.addWidget(table)
            for row, item in enumerate(rows):
                table.setItem(row, 0, QTableWidgetItem(tr(item.group)))
                table.setItem(row, 1, QTableWidgetItem(tr(item.label)))
                edit = ShortcutEdit()
                edit.setText(shortcuts.display(self.model.keys[item.command]))
                edit.record = lambda value, k=item.command: self.model.keys.update({k: value})
                editors[item.command] = edit
                table.setCellWidget(row, 2, edit)
            def search(text, widget=table, items=rows):
                for i, item in enumerate(items):
                    widget.setRowHidden(i, not self.model.key_matches(item, text))
            query.textChanged.connect(search)

        def defaults():
            for item in self.model.commands:
                editors[item.command].set_sequence(item.default)
        self._button(layout, "Restore defaults", defaults)

    def _storage(self, layout):
        container = QVBoxLayout()
        layout.addLayout(container)
        self.storage_panel = container
        self.model.scan()
        self._storage_progress()

    def _storage_progress(self):
        panel = self.storage_panel
        while panel.count():
            panel.takeAt(0).widget().deleteLater()
        panel.addWidget(self._note(tr("Checking storage…")))
        self.buttons.setEnabled(False)

        timer = QTimer(self)

        def poll():
            if not self.model.ready():
                return
            timer.stop()
            timer.deleteLater()
            self.buttons.setEnabled(True)
            panel.takeAt(0).widget().deleteLater()
            if self.model.storage_status:
                panel.addWidget(self._note(self.model.storage_status))
            self._button(panel, "Refresh", lambda: (self.model.scan(), self._storage_progress()))
            report = self.model.storage
            if report is None:
                return
            selected = set()
            if report.options():
                grid = self._card(panel)
                for i, (category, total) in enumerate(report.options()):
                    check = QCheckBox(tr(category))
                    grid.addWidget(check, i, 0)
                    grid.addWidget(QLabel(storage.size_text(total)), i, 1, Qt.AlignmentFlag.AlignRight)
                    check.toggled.connect(lambda on, k=category: toggle(k, on))

                def toggle(key, on):
                    (selected.add if on else selected.discard)(key)
                    clean.setEnabled(bool(selected))
                    clean.setText(tr("Free up space") + " · " + storage.size_text(
                        sum(f.size for f in report.plan(selected))))

                def remove():
                    question = storage.confirmation(report.plan(selected))
                    if QMessageBox.question(self, tr("Storage"), question, QMessageBox.StandardButton.Yes |
                                            QMessageBox.StandardButton.No, QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
                        self.model.remove(selected)
                        self._storage_progress()
                clean = self._button(panel, "Free up space", remove)
                clean.setEnabled(False)
            else:
                panel.addWidget(self._note(tr("No removable files found.")))
            for name, root, totals in report.areas:
                grid = self._card(panel)
                label = QLabel(tr(name))
                label.setStyleSheet("font-weight:600")
                grid.addWidget(label, 0, 0)
                grid.addWidget(QLabel(storage.size_text(sum(totals.values()))), 0, 1, Qt.AlignmentFlag.AlignRight)
                path = self._note(str(root).replace(chr(92), chr(92) + "\u200b"))
                path.setToolTip(str(root))
                path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                grid.addWidget(path, 1, 0, 1, 2)
                for i, (label, size) in enumerate(totals.most_common(), 2):
                    grid.addWidget(QLabel(tr(label)), i, 0)
                    grid.addWidget(QLabel(storage.size_text(size)), i, 1, Qt.AlignmentFlag.AlignRight)
            if report.skipped:
                panel.addWidget(self._note(tr("Some files could not be counted.")))
        timer.timeout.connect(poll)
        timer.start(75)

    def _interface(self, layout):
        card = QFrame()
        card.setProperty("settingsCard", True)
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
        sample.setProperty("settingsCard", True)
        sample.setFrameShape(QFrame.Shape.StyledPanel)
        line = QHBoxLayout(sample)
        self.example = QLabel(tr("Example"))
        self.cell = QLabel("Si   ·   520.7 cm⁻¹   ·   14 820 a.u.")
        self.cell.setWordWrap(True)
        self.example_button = QPushButton(tr("Fit"))
        self.example_button.setAutoDefault(False)
        self.example_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.example_button.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        line.addWidget(self.example)
        line.addWidget(self.cell, 1)
        line.addWidget(self.example_button)
        layout.addWidget(sample)
        self.preview()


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
            notice = self.model.commit(self.frontend.currentData(), self.language.currentData(), self.scale_values(),
                                       self.parentWidget()._store_live_plot_settings)
        except ERRORS as exc:
            QMessageBox.warning(self, self.windowTitle(), str(exc))
            return
        parent = self.parentWidget()
        if parent is not None:
            if self.model.refresh_keys:
                from .finder_menu import refresh_shortcuts
                refresh_shortcuts(parent)
            if self.model.changed_grants:
                parent._refresh_presentation_permissions()
                parent._refresh_analysis_preview_permissions()
                parent.refresh_numerical_methods()
                if getattr(parent, "_plugin_manager_dialog", None):
                    parent._plugin_manager_dialog._refresh()
            parent.interface_scale = self.model.scale
            parent._applied_density = None
            parent._update_interface_scaling()
        if notice:
            QMessageBox.information(self, tr("Shell"), notice)
        self.accept()
        return True


def show_frontend_settings(parent: QWidget, *, page="interface") -> None:
    dialog = InterfaceDialog(parent)
    try:
        dialog.nav.setCurrentRow(next(i for i, entry in enumerate(dialog.model.pages) if entry.id == page))
        if dialog.exec() and dialog.next_command:
            dialog.model.invoke(parent.presentation, dialog.next_command)
    finally:
        dialog.deleteLater()
