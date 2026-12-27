from __future__ import annotations

from PySide6.QtCore import QItemSelectionModel, Signal, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QLabel, QMenu, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget

from vibrational_finder.ui.language import caption, header_tips, headers, tr
from vibrational_finder.apps.accepted_phases import accepted_table
from vibrational_finder.interface_model.panels import ACCEPTED
from vibrational_finder.interface_model.result_help import score_tip
from vibrational_finder.models import VibrationalMatchResult
from vibrational_finder.ui.managed_table import ManagedColumnTable, context_row_keys
from vibrational_finder.ui.phase_color_delegate import PhaseColorDelegate
from vibrational_finder.ui.reference_card_actions import ReferenceFormatProvider, add_reference_export_actions


class AcceptedComponentsWorkspace(QWidget):
    visibilityChanged = Signal(str, bool)
    colorRequested = Signal(str)
    removeRequested = Signal(str)
    clearRequested = Signal()
    exportRequested = Signal(object, str)

    def __init__(
        self, parent: QWidget | None = None, *, table_spec=ACCEPTED, reference_formats: ReferenceFormatProvider | None = None,
    ) -> None:
        super().__init__(parent)
        self._reference_formats = reference_formats
        self._table_spec = table_spec
        self.setObjectName("acceptedComponentsPanel")
        self._visible_keys: set[str] = set()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)
        self.title_label = caption(QLabel(), self._table_spec.label_key)
        self.title_label.setProperty("uiRole", "sectionTitle")
        layout.addWidget(self.title_label)
        self.table = ManagedColumnTable(0, len(self._table_spec.columns), default_proportions=(0.17, 0.61, 0.22))
        self.table.setObjectName("acceptedComponentsTable")
        self.table.setHorizontalHeaderLabels([column.label for column in self._table_spec.columns])
        headers(self.table, tuple(c.label_key for c in self._table_spec.columns))
        header_tips(self.table, tuple(c.tooltip for c in self._table_spec.columns))
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(26)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.set_column_layout_editable(False)
        self.table.setItemDelegateForColumn(0, PhaseColorDelegate(self.table))
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.cellDoubleClicked.connect(self._edit_color_cell)
        self._menu = QMenu(self.table)
        self._menu.setObjectName("acceptedResultsMenu")
        layout.addWidget(self.table, 1)

    def set_components(
        self,
        results: list[VibrationalMatchResult],
        visible_keys: set[str],
        colors: dict[str, str],
        *,
        scored: bool = True,
    ) -> None:
        data = accepted_table(results, visible_keys, colors, scored=scored)
        caption(self.title_label, self._table_spec.label_key if scored else data.title)
        self._visible_keys = {row.target.id for row in data.rows if row.visible}
        selected = {
            index.data(Qt.ItemDataRole.UserRole) for index in self.table.selectionModel().selectedRows()
        }
        self.table.clearSelection()
        self.table.setRowCount(len(data.rows))
        flags = QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
        for row, entry in enumerate(data.rows):
            key = entry.target.id
            rgb, label, match = entry.cells
            color = QTableWidgetItem()
            color.setBackground(QColor(rgb))
            color.setToolTip(tr("Double-click to change the phase color"))
            if entry.selection_origin:
                label = f"{label} · {tr(entry.selection_origin)}"
            name = QTableWidgetItem(label)
            suffix = "" if entry.visible else " " + tr("(hidden on plot)")
            name.setToolTip(name.text() + suffix)
            if suffix:
                font = name.font()
                font.setItalic(True)
                name.setFont(font)
            score = QTableWidgetItem(f"{match:.1f}" if match is not None else "—")
            score.setToolTip(score_tip(entry, 2))
            for column, item in enumerate((color, name, score)):
                item.setData(Qt.ItemDataRole.UserRole, key)
                self.table.setItem(row, column, item)
            if key in selected:
                self.table.selectionModel().select(self.table.model().index(row, 0), flags)

    def _edit_color_cell(self, row: int, column: int) -> None:
        item = self.table.item(row, 0)
        if column == 0 and item is not None:
            self.colorRequested.emit(item.data(Qt.ItemDataRole.UserRole))

    def _show_context_menu(self, position) -> None:
        item = self.table.itemAt(position)
        self._menu.clear()
        if item is not None:
            key = item.data(Qt.ItemDataRole.UserRole)
            keys = context_row_keys(self.table, item.row())
            visible = key in self._visible_keys
            self._menu.addAction(tr("Hide from plot" if visible else "Show on plot"),
                                 lambda: self.visibilityChanged.emit(key, not visible))
            self._menu.addAction(tr("Change color…"), lambda: self.colorRequested.emit(key))
            self._menu.addSeparator()
            add_reference_export_actions(self._menu, self.exportRequested.emit, keys, self._reference_formats)
            self._menu.addSeparator()
            self._menu.addAction(tr("Remove result"), lambda: self.removeRequested.emit(key))
        if self.table.rowCount():
            self._menu.addAction(tr("Clear {name}").replace("{name}", self.title_label.text().lower()), self.clearRequested.emit)
            self._menu.popup(self.table.viewport().mapToGlobal(position))

