from __future__ import annotations

import sys
from collections.abc import Iterable

from PySide6.QtCore import QPoint, QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import QMenu, QTreeWidget, QTreeWidgetItem

from vibrational_finder.ui.language import caption, tr, watch
from vibrational_finder.models import ObservedSpectrum
from vibrational_finder.project_series import ProjectSeries
from vibrational_finder.interface_model.project_tree_edit import MeasurementTree, matching_rows


class ProjectTree(QTreeWidget):
    object_open_requested = Signal(str, str)
    object_rename_requested = Signal(str, str)
    object_delete_requested = Signal(str, str)
    series_create_requested = Signal()
    object_move_to_series_requested = Signal(str, str, str)
    spectrum_visibility_requested = Signal(str, str, bool)
    active_spectrum_requested = Signal(str)
    map_requested = Signal(int)
    result_requested = Signal(object)
    project_selected = Signal()
    object_reorder_requested = Signal(str, str, int)

    def __init__(self) -> None:
        super().__init__()
        if sys.platform == "darwin":
            self.setVerticalScrollMode(self.ScrollMode.ScrollPerPixel)
        caption(self, "Data", "setHeaderLabel")
        caption(self,
            "Project tree\nSelect a spectrum to make it active.\n"
            "Select the project name to return to its reference comparison, if present.\n"
            "Checkboxes show or hide spectra or a complete series.\n"
            "Double click a spectrum to show only it.", "setToolTip"
        )
        self._updating = False
        self._tree_model = MeasurementTree((), ())
        self._checked_ids: set[str] = set()
        self._spectrum_order: list[str] = []
        self._spectrum_items: dict[str, QTreeWidgetItem] = {}
        self._series_items: dict[str, QTreeWidgetItem] = {}
        self._series_names: list[tuple[str, str]] = []
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_context_menu)
        self.itemClicked.connect(self._open_map)
        self.itemDoubleClicked.connect(self._on_item_double_clicked)
        self.itemChanged.connect(self._on_item_changed)
        self.currentItemChanged.connect(self._on_current_item_changed)

    def set_project(
        self,
        *,
        project_id: str,
        project_name: str,
        spectra: list[ObservedSpectrum],
        series: list[ProjectSeries],
        spectrum_order_ids: list[str],
        visible_spectrum_ids: Iterable[str],
        maps=(), artifacts=(),
    ) -> None:
        expansion = self._capture_expansion_state()
        self._tree_token = object()
        self._updating = True
        self.clear()
        self._spectrum_items = {}
        self._series_items = {}
        self._series_names = [(item.id, item.name) for item in series]
        by_id = {item.id: item for item in spectra}
        self._spectrum_order = list(dict.fromkeys(
            [item for item in spectrum_order_ids if item in by_id] + list(by_id)
        ))
        self._checked_ids = set(by_id).intersection(visible_spectrum_ids)

        root = QTreeWidgetItem([project_name])
        root.setData(0, Qt.ItemDataRole.UserRole, ("project", project_id))
        self.addTopLevelItem(root)
        self._tree_model = MeasurementTree(self._spectrum_order, ((g.id, g.spectrum_ids) for g in series))
        for group in series:
            series_item = QTreeWidgetItem([group.name])
            series_item.setData(0, Qt.ItemDataRole.UserRole, ("series", group.id))
            series_item.setFlags(series_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            self._series_items[group.id] = series_item
            root.addChild(series_item)
        no_series = None
        for number, spectrum_id in enumerate(self._spectrum_order, 1):
            parent = self._series_items.get(self._tree_model.parents.get(spectrum_id))
            if parent is None:
                if no_series is None:
                    no_series = QTreeWidgetItem()
                    no_series.setData(0, Qt.ItemDataRole.UserRole, ("group", "unassigned"))
                    root.addChild(no_series)
                parent = no_series
            self._add_spectrum_item(parent, by_id[spectrum_id], number)

        from vibrational_finder.interface_model.scientific_results import spectrum_result_groups
        for source, title, rows in spectrum_result_groups(artifacts):
            parent = self._spectrum_items.get(source)
            if parent is None:
                continue
            branch = QTreeWidgetItem(parent,[title])
            branch.setData(0, Qt.ItemDataRole.UserRole, ("group",rows[0][1].id))
            for label, ref in rows:
                leaf = QTreeWidgetItem(branch,[label])
                leaf.setData(0, Qt.ItemDataRole.UserRole, ("result",ref.id))
                leaf.setData(0, Qt.ItemDataRole.UserRole+1,ref)
                leaf.setToolTip(0,label)
        from vibrational_finder.services.project_maps import map_groups, map_series
        branches = {}
        for label, children in map_groups(map_series(maps)):
            branch = branches[label] = QTreeWidgetItem(root)
            branch.setData(0, Qt.ItemDataRole.UserRole, ("group", label))
            for index, uid, name in children:
                leaf = QTreeWidgetItem(branch, [name])
                leaf.setData(0, Qt.ItemDataRole.UserRole, ("map", uid))
                leaf.setData(0, Qt.ItemDataRole.UserRole + 1, index)

        def translate_items(tree):
            with QSignalBlocker(tree):
                for label, branch in branches.items():
                    branch.setText(0, tr(label))
                    for i in range(branch.childCount()):
                        branch.child(i).setToolTip(0, tr("Click to open the map."))
                if no_series is not None:
                    no_series.setText(0, tr("No series"))
                for item in tree._series_items.values():
                    item.setToolTip(0, tr("Project series\nCheckbox: show or hide every spectrum in this series."))
                hint = tr("Select: make active. Checkbox: plot visibility. Double click: show only.")
                for item in tree._spectrum_items.values():
                    kind = item.data(0, Qt.ItemDataRole.UserRole + 1)
                    item.setToolTip(0, tr("{kind} spectrum").replace("{kind}", kind) + "\n" + hint)

        watch(self, "tree_items", translate_items)
        self._restore_expansion_state(root, expansion)
        self._refresh_series_check_states()
        self._updating = False

    def _add_spectrum_item(self, parent: QTreeWidgetItem, spectrum: ObservedSpectrum, number: int) -> None:
        child = QTreeWidgetItem([f"{number:02d}  {spectrum.name}"])
        child.setData(0, Qt.ItemDataRole.UserRole, ("spectrum", spectrum.id))
        child.setFlags(child.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        child.setCheckState(0, Qt.CheckState.Checked if spectrum.id in self._checked_ids else Qt.CheckState.Unchecked)
        kind = "Raman" if spectrum.kind.value == "raman" else "FTIR"
        child.setData(0, Qt.ItemDataRole.UserRole + 1, kind)
        child.setData(0, Qt.ItemDataRole.UserRole + 2, spectrum.name)
        self._spectrum_items[spectrum.id] = child
        parent.addChild(child)

    def checked_spectrum_ids(self) -> list[str]:
        return [item for item in self._spectrum_order if item in self._checked_ids]

    def set_checked_spectrum_ids(self, spectrum_ids: Iterable[str]) -> None:
        self._checked_ids = set(spectrum_ids).intersection(self._spectrum_items)
        self._updating = True
        try:
            for spectrum_id, item in self._spectrum_items.items():
                checked = spectrum_id in self._checked_ids
                item.setCheckState(0, Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            self._refresh_series_check_states()
        finally:
            self._updating = False

    def current_object(self) -> tuple[str, str] | None:
        item = self.currentItem()
        data = item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None
        if data and data[0] in {"series", "spectrum"}:
            return str(data[0]), str(data[1])
        return None

    def current_series_id(self) -> str | None:
        item = self.currentItem()
        while item is not None:
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if data and data[0] == "series":
                return str(data[1])
            item = item.parent()
        return None

    def select_object(self, object_type: str, object_id: str) -> None:
        if object_type == "project":
            item = self.topLevelItem(0)
            if item is None or item.data(0, Qt.ItemDataRole.UserRole) != (object_type, object_id):
                return
        else:
            item = self._series_items.get(object_id) if object_type == "series" else self._spectrum_items.get(object_id)
        if item is not None:
            self.setCurrentItem(item)
            self.scrollToItem(item)

    def _capture_expansion_state(self) -> dict[tuple[str, str], bool]:
        result: dict[tuple[str, str], bool] = {}

        def visit(item: QTreeWidgetItem) -> None:
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if data and len(data) == 2:
                result[(str(data[0]), str(data[1]))] = item.isExpanded()
            for index in range(item.childCount()):
                visit(item.child(index))

        for index in range(self.topLevelItemCount()):
            visit(self.topLevelItem(index))
        return result

    def expansion_state(self) -> dict[str, bool]:
        return {
            f"{kind}:{object_id}": expanded
            for (kind, object_id), expanded in self._capture_expansion_state().items()
            if kind in {"project", "series", "group"}
        }

    def restore_expansion_state(self, state: dict[str, bool] | None) -> None:
        parsed: dict[tuple[str, str], bool] = {}
        for key, expanded in (state or {}).items():
            kind, separator, object_id = str(key).partition(":")
            if separator and kind in {"project", "series", "group"} and object_id:
                parsed[(kind, object_id)] = bool(expanded)
        root = self.topLevelItem(0)
        if root is not None:
            self._restore_expansion_state(root, parsed)

    def _restore_expansion_state(self, root: QTreeWidgetItem, state: dict[tuple[str, str], bool]) -> None:
        def visit(item: QTreeWidgetItem) -> None:
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if data:
                key = (str(data[0]), str(data[1]))
                item.setExpanded(state.get(key, str(data[0]) in {"project", "group"}))
            for index in range(item.childCount()):
                visit(item.child(index))

        visit(root)

    def _refresh_series_check_states(self) -> None:
        names = {key: item.data(0, Qt.ItemDataRole.UserRole + 2) for key, item in self._spectrum_items.items()}
        for key, label in self._tree_model.labels(self._checked_ids, names):
            item = self._spectrum_items[key]
            if item.text(0) != label:
                item.setText(0, label)
        states = (Qt.CheckState.Unchecked, Qt.CheckState.Checked, Qt.CheckState.PartiallyChecked)
        for key, name in self._series_names:
            item = self._series_items[key]
            label, state = self._tree_model.series_row(key, name, self._checked_ids)
            if item.text(0) != label:
                item.setText(0, label)
            if item.checkState(0) != states[state]:
                item.setCheckState(0, states[state])

    def _on_item_changed(self, item: QTreeWidgetItem, _column: int) -> None:
        if self._updating:
            return
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data:
            return
        kind, object_id = data
        if kind in {"series", "spectrum"}:
            self.spectrum_visibility_requested.emit(
                kind, str(object_id), item.checkState(0) == Qt.CheckState.Checked,
            )

    def _on_item_double_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if data and data[0] == "spectrum":
            self.object_open_requested.emit("spectrum", str(data[1]))
        elif data and data[0] == "result":
            self.result_requested.emit(item.data(0, Qt.ItemDataRole.UserRole+1))

    def _open_map(self, item: QTreeWidgetItem, _column: int) -> None:
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if data and data[0] == "map":
            self.map_requested.emit(item.data(0, Qt.ItemDataRole.UserRole + 1))

    def _on_current_item_changed(self, current: QTreeWidgetItem | None, _previous: QTreeWidgetItem | None) -> None:
        data = current.data(0, Qt.ItemDataRole.UserRole) if current is not None else None
        if data and data[0] == "spectrum":
            self.active_spectrum_requested.emit(str(data[1]))
        elif data and data[0] == "project" and not self._updating:
            self.project_selected.emit()

    def find_measurement(self, query):
        rows = [(("series", key), name) for key, name in self._series_names]
        rows.extend((("spectrum", key), self._spectrum_items[key].data(0, Qt.ItemDataRole.UserRole + 2))
                    for key in self._spectrum_order)
        matches = matching_rows(rows, query, self.current_object())
        if matches:
            kind, key = matches[0]
            item = (self._series_items if kind == "series" else self._spectrum_items)[key]
            self.scrollToItem(item)
            self.setCurrentItem(item)
        return bool(matches)

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        from PySide6.QtGui import QKeySequence
        from PySide6.QtWidgets import QInputDialog
        if event.matches(QKeySequence.StandardKey.Find):
            query, ok = QInputDialog.getText(self, tr("Data"), tr("Name"), text=getattr(self, "_query", ""))
            if ok and query.strip():
                self._query = query
                if not self.find_measurement(query):
                    from PySide6.QtWidgets import QApplication
                    QApplication.beep()
            return
        current = self.currentItem()
        data = current.data(0, Qt.ItemDataRole.UserRole) if current is not None else None
        if data:
            kind, object_id = str(data[0]), str(data[1])
            if event.key() == Qt.Key.Key_F2 and kind in {"project", "series", "spectrum"}:
                self.object_rename_requested.emit(kind, object_id)
                return
            if event.key() == Qt.Key.Key_Delete and kind in {"series", "spectrum"}:
                self.object_delete_requested.emit(kind, object_id)
                return
        super().keyPressEvent(event)

    def _show_context_menu(self, position: QPoint) -> None:
        item = self.itemAt(position)
        data = item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None
        if not data or data[0] not in {"project", "series", "spectrum"}:
            return
        kind, object_id = str(data[0]), str(data[1])
        menu = QMenu(self)
        add_action = menu.addAction(tr("Add series")) if kind == "project" else None
        open_action = menu.addAction(tr("Open")) if kind == "spectrum" else None
        rename_action = menu.addAction(tr("Rename"))
        up_action = menu.addAction(tr("Move up")) if kind in {"series", "spectrum"} else None
        down_action = menu.addAction(tr("Move down")) if kind in {"series", "spectrum"} else None
        moves: list[tuple[object, str]] = []
        if kind == "spectrum":
            move_menu = menu.addMenu(tr("Move to series"))
            moves.append((move_menu.addAction(tr("No series")), ""))
            if self._series_names:
                move_menu.addSeparator()
                moves.extend((move_menu.addAction(name), series_id) for series_id, name in self._series_names)
        delete_action = menu.addAction(tr("Delete series" if kind == "series" else "Delete")) if kind != "project" else None
        token = self._tree_token
        action = menu.exec(self.viewport().mapToGlobal(position))
        if action is None or token is not self._tree_token:
            return
        if action == add_action:
            self.series_create_requested.emit()
        elif action == open_action:
            self.object_open_requested.emit(kind, object_id)
        elif action == rename_action:
            self.object_rename_requested.emit(kind, object_id)
        elif action == up_action:
            self.object_reorder_requested.emit(kind, object_id, -1)
        elif action == down_action:
            self.object_reorder_requested.emit(kind, object_id, 1)
        elif action == delete_action:
            self.object_delete_requested.emit(kind, object_id)
        else:
            for move_action, target in moves:
                if action == move_action:
                    self.object_move_to_series_requested.emit(kind, object_id, target)
                    break
