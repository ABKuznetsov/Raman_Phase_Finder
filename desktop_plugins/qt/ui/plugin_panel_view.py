"""Qt renders plugin declarations into forms; providers supply no widgets."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QLayout, QCheckBox, QHBoxLayout, QMessageBox,
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QGroupBox, QLabel, QLineEdit,
    QPushButton, QScrollArea, QVBoxLayout, QWidget, QTableWidget, QTableWidgetItem, QHeaderView, QAbstractItemView,
)

from vibrational_finder.ui import language as i18n
from vibrational_finder.interface_model.method_editor import editor_parameters
from vibrational_finder.interface_model.plugin_presentation import (
    filtered_panel_rows, panel_caption, panel_result_views, panel_rows, panel_detail,
    export_panel_reference, panel_reference,
)
from vibrational_finder.plugin_api.background import ParameterSpec, Scalar
from vibrational_finder.plugin_api.ui import PanelDescriptor, PanelResultView, FileParameter, ChoiceParameter
from vibrational_finder.plugin_host.presentation_dispatch import PresentationAction


def _plain(text: str) -> QLabel:
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return i18n.caption(label, text) if text else label


class _ParameterForm(QWidget):
    def __init__(self, schema: tuple[ParameterSpec, ...], advanced=()) -> None:
        super().__init__()
        self._schema = schema
        self._edits = {}
        layout = QFormLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        layout.setVerticalSpacing(6)
        layout.setHorizontalSpacing(10)
        layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        toggle = None
        for field in schema:
            if field.id in advanced and toggle is None:
                toggle = i18n.caption(QCheckBox(), "Advanced settings")
                layout.addRow(toggle)
            label = _plain(field.label)
            label.setWordWrap(False)
            if isinstance(field, FileParameter):
                label = i18n.caption(QPushButton(), field.label)
                edit = QLineEdit()
                edit.setReadOnly(True)
                def choose(_checked=False, spec=field, dest=edit):
                    title = i18n.tr(spec.label)
                    path, _ = QFileDialog.getOpenFileName(self, title, "", f"{title} ({spec.pattern})")
                    if path:
                        dest.setText(path)
                        dest.setToolTip(path)
                label.clicked.connect(choose)
            elif isinstance(field, ChoiceParameter):
                edit = QComboBox()
                for item in field.choices:
                    i18n.choice(edit, item, item)
                edit.setCurrentIndex(edit.findData(field.default))
                label.setBuddy(edit)
            elif field.kind == "text":
                edit = QLineEdit(field.default)
                edit.setMaxLength(256)
            else:
                edit = QLineEdit(str(field.default))
                label.setBuddy(edit)
                edit.setToolTip(f"{field.minimum}–{field.maximum}" + ("; odd integers" if field.odd_only else ""))
            if isinstance(edit, QComboBox):
                edit.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
            edit.setMinimumHeight(max(edit.sizeHint().height(), edit.fontMetrics().height() + 14))
            layout.addRow(label, edit)
            if field.id in advanced:
                layout.setRowVisible(edit, False)
                toggle.toggled.connect(lambda checked, target=edit: layout.setRowVisible(target, checked))
            self._edits[field.id] = edit

    def values(self) -> dict[str, Scalar]:
        return editor_parameters(self, {key: edit.currentData() if isinstance(edit, QComboBox) else edit.text().strip()
                                        for key, edit in self._edits.items()})

    @property
    def parameters(self):
        return self._schema


class _PanelTable(QTableWidget):
    def sizeHint(self):
        size = super().sizeHint()
        size.setHeight(self.minimumHeight())
        return size


class PluginPanelView(QWidget):
    """Run only declared actions and open host-owned views of saved material."""

    rowPicked = Signal(object, int, object)

    def __init__(
        self, panel: PanelDescriptor, actions: tuple[PresentationAction, ...],
        invoke: Callable[[PresentationAction, dict[str, Scalar]], None],
        show_result: Callable[[PanelResultView], None], *, close: Callable[[], None] | None = None,
        create_reference: Callable[[dict], None] | None = None,
    ) -> None:
        super().__init__()
        self.setObjectName("pluginPanelView")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(8)
        if panel.target_id == "sidebar.tab":
            layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        title = _plain(panel.title)
        title.setProperty("uiRole", "sectionTitle")
        header = QHBoxLayout()
        header.addWidget(title, 1)
        layout.addLayout(header)
        from .learning_help import plugin_help
        plugin_help(self, header, panel)
        if isinstance(panel.description, str) and panel.description:
            layout.addWidget(_plain(panel.description[:2000]))
        for action in actions:
            inline = panel.target_id == "sidebar.tab"
            group = QWidget() if inline else QGroupBox(action.descriptor.label.replace("&", "&&"))
            group_layout = QVBoxLayout(group)
            group_layout.setSpacing(4)
            if inline:
                group_layout.setContentsMargins(0, 0, 0, 0)
            plugin_help(group, group_layout, action.descriptor)
            if isinstance(action.descriptor.description, str) and action.descriptor.description:
                group_layout.addWidget(_plain(action.descriptor.description[:2000]))
            form = _ParameterForm(action.descriptor.parameters, action.descriptor.advanced_parameters)
            if action.descriptor.parameters:
                group_layout.addWidget(form)
            button = i18n.caption(QPushButton(), action.descriptor.label.replace("&", "&&") if inline else "Run")
            group_layout.addWidget(button)
            error = _plain("")
            error.hide()
            group_layout.addWidget(error)

            def execute(_checked=False, selected=action, edits=form, hint=error):
                try:
                    values = edits.values()
                except ValueError as exc:
                    i18n.caption(hint, str(exc))
                    hint.show()
                    return
                hint.hide()
                invoke(selected, values)

            button.clicked.connect(execute)
            layout.addWidget(group)
        for result in panel_result_views(panel):
            button = QPushButton(result.title.replace("&", "&&"))
            button.clicked.connect(lambda _checked=False, selected=result: show_result(selected))
            layout.addWidget(button)
        self.caption = _plain("")
        self.table = _PanelTable()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().hide()
        self.table.setMinimumHeight(160)
        self.table.setStyleSheet("QTableWidget::item { padding: 2px 3px; } "
                                 "QHeaderView::section { padding: 4px 3px; }")
        self.table.verticalHeader().setDefaultSectionSize(max(28, self.table.fontMetrics().height() + 10))
        self.table.horizontalHeader().setMinimumSectionSize(26)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._data = None
        self._hidden = frozenset()
        self.hide_weak = i18n.caption(QCheckBox(), "Hide below 1%")
        i18n.caption(self.hide_weak, "Use unrounded areas. Unknown areas remain visible.", "setToolTip")
        self.hide_weak.toggled.connect(self._filter_rows)
        self._create_reference = create_reference
        self.save_card = i18n.caption(QPushButton(), "Save as reference…")
        i18n.caption(self.save_card, "Review all modes and save to the User Library. Hidden rows are included.", "setToolTip")
        self.save_card.clicked.connect(self._review_card)
        self.export_card = i18n.caption(QPushButton(), "Export .rref…")
        self.export_card.clicked.connect(self._export_card)
        self.options = QWidget()
        options = QHBoxLayout(self.options)
        options.setContentsMargins(0, 0, 0, 0)
        options.addWidget(self.hide_weak)
        options.addStretch(1)
        options.addWidget(self.save_card)
        options.addWidget(self.export_card)
        self.detail = _plain("")
        self.table.currentCellChanged.connect(self._selection)
        for control in (self.caption, self.options, self.table, self.detail):
            control.hide()
            layout.addWidget(control)
        layout.setStretchFactor(self.table, 1)
        layout.addStretch(1)
        self._spacer = layout.count() - 1
        if close is not None:
            button = i18n.caption(QPushButton(), "Close plugin panel")
            button.clicked.connect(close)
            layout.addWidget(button)

    def _review_card(self):
        if self._data and self._data.reference_json and self._create_reference:
            self._create_reference(panel_reference(self._data))

    def _export_card(self):
        data = self._data
        if not data or not data.reference_json:
            return
        path, _ = QFileDialog.getSaveFileName(self, i18n.tr("Export .rref…"), "Raman.rref", "Raman (*.rref)")
        if path:
            try:
                export_panel_reference(data, path)
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, i18n.tr("Export .rref…"), i18n.tr(str(exc)))

    def clear_table(self):
        self._data = None
        self.options.hide()
        self.detail.hide()
        self.caption.hide()
        self.table.hide()
        self.layout().setStretch(self._spacer, 1)

    def show_table(self, data):
        self._data = data
        self.hide_weak.setVisible(bool(data.low_area_rows))
        self.save_card.setVisible(bool(data.reference_json and self._create_reference))
        self.export_card.setVisible(bool(data.reference_json))
        self.options.setVisible(bool(data.reference_json or data.low_area_rows))
        i18n.watch(self.caption, "result", lambda obj: obj.setText(panel_caption(data)))
        self.caption.show()
        self.layout().setStretch(self._spacer, 0 if data.rows else 1)
        i18n.watch(self, "table", lambda obj: obj._render_table())
        self.table.setVisible(bool(data.rows))
        self._filter_rows(reset=True)
        self.table.scrollToTop()

    def _filter_rows(self, *_args, reset=False):
        data = self._data
        if data is None:
            return
        self._hidden, current = filtered_panel_rows(
            data, self.hide_weak.isChecked(), -1 if reset else self.table.currentRow())
        blocked = self.table.blockSignals(True)
        try:
            for i in range(len(data.rows)):
                self.table.setRowHidden(i, i in self._hidden)
            self.table.setCurrentCell(current, 0)
            if current >= 0:
                self.table.selectRow(current)
                self.table.scrollToItem(self.table.item(current, 0), QAbstractItemView.ScrollHint.PositionAtCenter)
        finally:
            self.table.blockSignals(blocked)
        self._selection()

    def select_plot_row(self, data, index):
        if self._data is not data or not 0 <= index < self.table.rowCount():
            return False
        self.table.setCurrentCell(index, 0)
        self.table.selectRow(index)
        self.table.scrollToItem(self.table.item(index, 0), QAbstractItemView.ScrollHint.PositionAtCenter)
        return True

    def _selection(self, *_):
        index = self.table.currentRow()
        text = panel_detail(self._data, index)
        self.detail.setText(text)
        self.detail.setVisible(bool(text))
        if self._data and self._data.plot_points:
            self.rowPicked.emit(self._data, index, self._hidden)

    def _render_table(self):
        data = self._data
        if data is None:
            return
        self.table.setColumnCount(len(data.columns))
        self.table.setHorizontalHeaderLabels([i18n.tr(k) for k in data.columns])
        self.table.setRowCount(len(data.rows))
        for i, row in enumerate(panel_rows(data)):
            for j, text in enumerate(row):
                item = QTableWidgetItem(text)
                item.setToolTip(text if "<" not in text else "")
                self.table.setItem(i, j, item)
        header = self.table.horizontalHeader()
        if len(data.columns) > 5:
            header.setStretchLastSection(False)
            header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
            self.table.resizeColumnsToContents()
            for j in range(len(data.columns)):
                self.table.setColumnWidth(j, min(260, self.table.columnWidth(j) + 10))
            header.setStretchLastSection(True)
        else:
            header.setStretchLastSection(False)
            header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self._selection()


def ask_action_parameters(parent: QWidget, action: PresentationAction) -> dict[str, Scalar] | None:
    return ask_plugin_parameters(parent, action.descriptor.label, action.descriptor.parameters)


def ask_plugin_parameters(
    parent: QWidget, title: str, schema: tuple[ParameterSpec, ...], *, note: str = "",
) -> dict[str, Scalar] | None:
    if not schema and not note:
        return {}
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    layout = QVBoxLayout(dialog)
    if note:
        layout.addWidget(_plain(note))
    form = _ParameterForm(schema)
    if schema:
        scroll = QScrollArea(dialog)
        scroll.setWidgetResizable(True)
        scroll.setWidget(form)
        layout.addWidget(scroll)
    error = _plain("")
    layout.addWidget(error)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Run")
    values = None

    def accept():
        nonlocal values
        try:
            values = form.values()
        except ValueError as exc:
            error.setText(str(exc))
            return
        dialog.accept()

    buttons.accepted.connect(accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    dialog.resize(490 if note else 450, min(540, (200 if note else 135) + 34 * len(schema)))
    try:
        return values if dialog.exec() == QDialog.DialogCode.Accepted else None
    finally:
        dialog.deleteLater()
