from __future__ import annotations

from collections.abc import Iterable
from html import escape
import json

from PySide6.QtCore import QSettings, QSize, Signal, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHeaderView,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QProgressDialog,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from vibrational_finder.ui import language as i18n
from vibrational_finder.interface_model import database_guide as db
from vibrational_finder.interface_model.data_sources import overview_details, package_label, source_name
from vibrational_finder.interface_model.data_sources import source_visible
from vibrational_finder.services.source_settings import SourceSettings, source_category
from vibrational_finder.plugin_api.data import SourceConnection
from vibrational_finder.services.editable_reference import USER_LIBRARY_NAME, user_reference_root
from vibrational_finder.services.rest_library_source import RestConnection
from vibrational_finder.services.spectroscopy_source_catalog import (
    SourceStatus, SpectroscopySourceCatalog,
)
from vibrational_finder.services.user_reference_store import UserReferenceStore
from vibrational_finder.ui.background_task import BackgroundTaskLane
from vibrational_finder.ui.rest_connection_dialog import RestConnectionDialog
from vibrational_finder.ui.user_reference_library import UserReferenceLibraryDialog


_REMOTE_LIBRARIES_SETTING = "sources/remote_catalogs_v1"
_REST_LIBRARIES_SETTING = "sources/rest_catalogs_v1"


class SourceOverviewTable(QTableWidget):
    def show_source(self, index, row, inspect):
        labels = (source_name(row.name), i18n.tr(row.state.capitalize()), overview_details(row, inspect=inspect))
        for column, value in enumerate(labels):
            item = QTableWidgetItem(value)
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            if column == 0:
                item.setData(Qt.ItemDataRole.UserRole, row.name)
                item.setData(Qt.ItemDataRole.UserRole + 1, (row, inspect))
            tooltip = "<br>".join(escape(part) for part in (value, row.path or row.website) if part)
            item.setToolTip(f"<qt>{tooltip}</qt>")
            self.setItem(index, column, item)

    def retranslate(self):
        for index in range(self.rowCount()):
            self.show_source(index, *self.item(index, 0).data(Qt.ItemDataRole.UserRole + 1))

    def sizeHintForColumn(self, column: int) -> int:  # noqa: N802 - Qt API
        hint = super().sizeHintForColumn(column)
        if column not in (0, 1):
            return hint
        metrics = self.fontMetrics()
        texts = (self.item(row, column) for row in range(self.rowCount()))
        cells = max((metrics.horizontalAdvance(item.text()) for item in texts if item), default=0) + 18
        heading = self.horizontalHeaderItem(column)
        header = self.horizontalHeader().fontMetrics().horizontalAdvance(heading.text()) + 20 if heading else 0
        return min(230, max(hint, cells, header))


class SourceActionCard(QFrame):
    def __init__(self, name: str, description: str) -> None:
        super().__init__()
        self.name = name
        self.setProperty("databaseGroup", True)
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(8, 7, 8, 8)
        self.grid.setColumnStretch(0, 1)
        self.grid.setColumnStretch(1, 1)
        title = QLabel()
        i18n.watch(title, "name", lambda label: label.setText(self.display_name()))
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setProperty("uiRole", "sectionTitle")
        title.setWordWrap(True)
        heading = QHBoxLayout()
        heading.addWidget(title, 1)
        info = QToolButton()
        info.setText("?")
        info.setProperty("databaseHelp", True)
        info.setFixedSize(24, 20)
        i18n.watch(info, "about", lambda obj: obj.setAccessibleName(i18n.tr("About {name}").format(name=self.display_name())))
        i18n.caption(info, description, "setToolTip")
        info.clicked.connect(lambda: QToolTip.showText(info.mapToGlobal(info.rect().bottomLeft()), info.toolTip(), info))
        heading.addWidget(info)
        self.grid.addLayout(heading, 0, 0, 1, 2)
        detail = i18n.label(description)
        detail.setTextFormat(Qt.TextFormat.PlainText)
        detail.setProperty("uiRole", "muted")
        detail.setWordWrap(True)
        self.grid.addWidget(detail, 1, 0, 1, 2)
        self.actions: dict[str, QPushButton] = {}
        self.preferred_package: str | None = None
        self.packages = QComboBox(self)
        i18n.watch(self.packages, "package", lambda obj: obj.setAccessibleName(
            i18n.tr("{name} package").format(name=self.display_name())))
        self.packages.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.packages.hide()
        self.grid.addWidget(self.packages, 2, 0, 1, 2)

    def display_name(self):
        return i18n.tr(self.name) if self.name == "Additional databases" else source_name(self.name)

    def add_action(self, key: str, label: str, callback, *, available: bool = True) -> QPushButton:
        offset, column = divmod(len(self.actions), 2)
        button = i18n.caption(QPushButton(), label)
        i18n.watch(button, "action", lambda obj: obj.setAccessibleName(f"{self.display_name()} · {i18n.tr(label)}"))
        button.setProperty("available", available)
        if key in {"update", "add_reference"}:
            button.setProperty("databaseAction", "emphasis")
        elif key in {"clear", "clear_index"}:
            button.setProperty("databaseAction", "clear")
        button.clicked.connect(lambda _checked=False: callback())
        self.grid.addWidget(button, offset + 3, column)
        self.actions[key] = button
        return button

    def set_busy(self, busy: bool) -> None:
        for key, button in self.actions.items():
            button.setEnabled(bool(button.property("available")) and (not busy or key in {"website", "manage"}))
        self.packages.setEnabled(not busy)


class RruffDownloadDialog(QDialog):
    """Keep instructions and the selected package alive during browser handoff."""

    def __init__(self, owner, guide, warning):
        super().__init__(owner)
        self.guide = guide
        self.warning = warning
        self.setWindowTitle("RRUFF")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setMinimumWidth(490)
        layout = QVBoxLayout(self)
        self.status = QLabel(warning)
        self.status.setVisible(bool(warning))
        steps = i18n.watch(QLabel(), "steps", lambda label: label.setText(guide.instructions()))
        link = QLabel(guide.url)
        for label in (self.status, steps, link):
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            layout.addWidget(label)
        buttons = QHBoxLayout()
        layout.addLayout(buttons)
        download = i18n.caption(QPushButton(), "Download in browser")
        download.setEnabled(db.downloads_enabled())
        download.clicked.connect(self.open_browser)
        install = i18n.caption(QPushButton(), "Install from ZIP…")
        install.clicked.connect(lambda: owner._install_file("RRUFF", guide.package, self))
        close = i18n.caption(QPushButton(), "Close")
        close.clicked.connect(self.reject)
        buttons.addWidget(download)
        buttons.addWidget(install)
        buttons.addStretch()
        buttons.addWidget(close)

    def open_browser(self):
        error = self.guide.open_browser(lambda url: QDesktopServices.openUrl(QUrl(url)))
        self.show_status(error or self.warning)

    def show_status(self, message):
        self.status.setText(message)
        self.status.setVisible(bool(message))
        self.adjustSize()


class SourceSettingsPanel(QWidget):
    sourcesChanged = Signal()
    updateRequested = Signal(str, str)
    installZipRequested = Signal(str, str, str)
    clearCacheRequested = Signal(str)
    buildIndexRequested = Signal(str)
    clearIndexRequested = Signal(str)
    cancelOperationRequested = Signal()

    def __init__(
        self, catalog: SpectroscopySourceCatalog, parent: QWidget | None = None, *,
        settings: QSettings | None = None, defer_refresh: bool = False,
        reference_lane: BackgroundTaskLane | None = None, document=None,
    ) -> None:
        super().__init__(parent)
        self.catalog = catalog
        self.source_settings = SourceSettings(catalog)
        self.manager = self.source_settings
        self.document = document
        self.settings = settings
        self._progress = None
        self._rruff_dialog = None
        self._populated = False
        self._operation_running = False
        self._reference_lane = reference_lane
        self._user_library_dialog: UserReferenceLibraryDialog | None = None
        self.source_action_cards: dict[str, SourceActionCard] = {}
        self.source_checkboxes: dict[str, QCheckBox] = {}
        self._card_column_count = 0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        filters = QHBoxLayout()
        self.source_filter = QComboBox()
        self.source_filter.setObjectName("sourceGroupFilter")
        i18n.choice(self.source_filter, "Main databases", "main")
        i18n.choice(self.source_filter, "Built-in", "builtin")
        i18n.choice(self.source_filter, "Plugins", "plugin")
        i18n.choice(self.source_filter, "My sources", "user")
        filters.addWidget(i18n.label("Show:"))
        filters.addWidget(self.source_filter)
        filters.addStretch(1)
        self.refresh_sources_button = i18n.caption(QPushButton(), "Refresh")
        self.refresh_sources_button.setObjectName("refreshSourcesButton")
        filters.addWidget(self.refresh_sources_button)
        layout.addLayout(filters)

        self._connections_card = SourceActionCard(
            "Additional databases", "Connect local folders, CSV lists, JSON catalogs or REST APIs.",
        )
        self.add_user_library_button = self._connections_card.add_action("csv", "CSV library…", self._choose_user_library)
        self.add_user_library_button.setObjectName("addUserLibraryButton")
        self.add_folder_library_button = self._connections_card.add_action("folder", "Folder…", self._choose_folder_library)
        self.add_folder_library_button.setObjectName("addFolderLibraryButton")
        self.add_url_button = self._connections_card.add_action("url", "JSON URL…", self._choose_url_library)
        self.add_url_button.setObjectName("addUrlLibraryButton")
        self.add_rest_button = self._connections_card.add_action("rest", "REST API…", self._choose_rest_library)
        self.add_rest_button.setObjectName("addRestLibraryButton")

        self.source_table = SourceOverviewTable(0, 3)
        self.source_table.setObjectName("sourceSettingsTable")
        i18n.headers(self.source_table, ("Database", "Status", "Details"))
        i18n.watch(self.source_table, "rows", SourceOverviewTable.retranslate, initial=False)
        self.source_table.setAlternatingRowColors(True)
        self.source_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.source_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.source_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.source_table.verticalHeader().hide()
        header = self.source_table.horizontalHeader()
        for column in (0, 1):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        overview = QHBoxLayout()
        overview.addWidget(self.source_table, 2)
        search_group = i18n.caption(QGroupBox(), "Databases used for search", "setTitle")
        search_group.setProperty("databaseGroup", True)
        search_layout = QVBoxLayout(search_group)
        search_scroll = QScrollArea()
        search_scroll.setProperty("databaseScroll", True)
        search_scroll.setWidgetResizable(True)
        search_body = QWidget()
        search_body.setObjectName("databaseScrollBody")
        self._search_options = QGridLayout(search_body)
        self._search_options.setContentsMargins(0, 0, 0, 0)
        self._search_options.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._search_options.setColumnStretch(0, 1)
        self._search_options.setColumnStretch(1, 1)
        search_scroll.setWidget(search_body)
        search_layout.addWidget(search_scroll)
        overview.addWidget(search_group, 1)
        layout.addLayout(overview, 2)

        title = i18n.label("Database management")
        title.setProperty("uiRole", "sectionTitle")
        layout.addWidget(title)
        management = QScrollArea()
        management.setProperty("databaseScroll", True)
        management.setWidgetResizable(True)
        cards = QWidget()
        cards.setObjectName("databaseScrollBody")
        self._card_columns = QHBoxLayout(cards)
        self._card_columns.setContentsMargins(2, 0, 8, 4)
        management.setWidget(cards)
        layout.addWidget(management, 3)
        self.operation_status = QLabel()
        i18n.value_label(self.operation_status, "", "Downloads and index updates are started from each database card.")
        self.operation_status.setObjectName("sourceOperationStatus")
        self.operation_status.setTextFormat(Qt.TextFormat.PlainText)
        self.operation_status.setWordWrap(True)
        layout.addWidget(self.operation_status)
        self.cancel_operation_button = i18n.caption(QPushButton(), "Cancel")
        self.cancel_operation_button.clicked.connect(self.cancelOperationRequested)
        self.cancel_operation_button.hide()
        layout.addWidget(self.cancel_operation_button, alignment=Qt.AlignmentFlag.AlignRight)

        self.source_filter.currentIndexChanged.connect(lambda _index: self.refresh())
        self.refresh_sources_button.clicked.connect(self.refresh)
        self._restore_source_settings()
        if not defer_refresh:
            self.refresh()

    def ensure_populated(self) -> None:
        if not self._populated:
            self.refresh()

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt API
        hint = super().minimumSizeHint()
        return QSize(min(hint.width(), 220), hint.height())

    def _visible_source_names(self) -> list[str]:
        mode = self.source_filter.currentData()

        return [name for name in self.catalog.names()
                if source_visible(source_category(self.catalog.descriptor(name)), mode)]

    def refresh(self) -> None:
        try:
            self.source_settings.sync()
        except (OSError, ValueError, TypeError) as exc:
            i18n.value_label(self.operation_status, str(exc), "")
        selected_name = self.selected_source_name()
        selected_packages = {
            name: card.packages.currentData() or card.preferred_package
            for name, card in self.source_action_cards.items()
        }
        names = self._visible_source_names()
        for name in names:
            self.catalog.refresh(name)
        rows = self.catalog.status_rows(names)
        while self._search_options.count():
            widget = self._search_options.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        for card in self.source_action_cards.values():
            card.hide()
            card.deleteLater()
        self.source_checkboxes.clear()
        self.source_action_cards.clear()
        self.source_table.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            self._write_source_row(row_index, row, selected_packages.get(row.name))
        self._place_source_checkboxes()
        self._place_source_cards(force=True)
        self._select_source(selected_name, names)
        self._apply_operation_state()
        self._populated = True

    def refresh_activated_sources(self, affected: Iterable[str]) -> None:
        """Repaint updated plugin metadata without opening their adapters or indexes."""
        if not self._populated:
            return
        changed = set(affected)
        names = self._visible_source_names()
        visible_changes = [name for name in names if name in changed]
        if not visible_changes and changed.isdisjoint(self.source_action_cards):
            return

        updated = {row.name: row for row in self.catalog.status_rows(visible_changes, inspect=False)}
        selected_name = self.selected_source_name()
        selected_packages = {}
        for name in changed:
            if name in self.source_action_cards:
                card = self.source_action_cards.pop(name)
                selected_packages[name] = card.packages.currentData() or card.preferred_package
                toggle = self.source_checkboxes.pop(name)
                for widget in (card, toggle):
                    widget.hide()
                    widget.deleteLater()
        for row_index in reversed(range(self.source_table.rowCount())):
            name = self.source_table.item(row_index, 0).data(Qt.ItemDataRole.UserRole)
            if name in changed and name not in updated:
                self.source_table.removeRow(row_index)

        for row_index, name in enumerate(names):
            if name not in updated:
                continue
            item = self.source_table.item(row_index, 0)
            if item is None or item.data(Qt.ItemDataRole.UserRole) != name:
                self.source_table.insertRow(row_index)
            self._write_source_row(row_index, updated[name], selected_packages.get(name), inspect=False)
        self.source_checkboxes = {name: self.source_checkboxes[name] for name in names}
        self.source_action_cards = {name: self.source_action_cards[name] for name in names}
        self._place_source_checkboxes()
        self._place_source_cards(force=True)
        self._select_source(selected_name, names)

    def _write_source_row(
        self, row_index: int, row: SourceStatus, selected_package: str | None, *, inspect: bool = True,
    ) -> None:
        name = row.name
        self.source_table.show_source(row_index, row, inspect)
        toggle = i18n.watch(QCheckBox(), "name", lambda obj: obj.setText(source_name(name)))
        toggle.setProperty("hasReferences", row.state == "ready" and row.count > 0)
        toggle.setChecked(row.enabled)
        i18n.caption(toggle, "Use in search. This does not download data.", "setToolTip")
        toggle.toggled.connect(lambda checked, name=name: self._set_search_source(name, checked))
        self.source_checkboxes[name] = toggle
        card = self._build_source_card(row, selected_package, inspect=inspect)
        card.set_busy(self._operation_running)
        self.source_action_cards[name] = card

    def _place_source_checkboxes(self) -> None:
        while self._search_options.count():
            self._search_options.takeAt(0)
        for index, toggle in enumerate(self.source_checkboxes.values()):
            self._search_options.addWidget(toggle, *divmod(index, 2))

    def _select_source(self, selected_name: str | None, names: list[str]) -> None:
        if names:
            self.source_table.selectRow(names.index(selected_name) if selected_name in names else 0)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        self._place_source_cards()

    def _place_source_cards(self, *, force: bool = False) -> None:
        cards = list(self.source_action_cards.values())
        show_connections = self.source_filter.currentData() != "plugin"
        self._connections_card.setVisible(show_connections)
        if show_connections:
            cards.insert(0, self._connections_card)
        count = min(len(cards), max(1, min(5, (self.width() - 20) // 255)))
        if not force and self._card_column_count == count:
            return
        self._card_column_count = count
        while self._card_columns.count():
            column = self._card_columns.takeAt(0).layout()
            while column.count():
                column.takeAt(0)
            column.deleteLater()
        columns = [QVBoxLayout() for _ in range(count)]
        heights = [0] * count
        for column in columns:
            self._card_columns.addLayout(column, 1)
        for card in cards:
            index = min(range(count), key=heights.__getitem__)
            columns[index].addWidget(card)
            heights[index] += card.sizeHint().height() + 6
        for column in columns:
            column.addStretch(1)

    def set_catalog(self, catalog: SpectroscopySourceCatalog, *, refresh: bool = True) -> None:
        self.catalog = catalog
        previous = self.source_settings
        self.source_settings = SourceSettings(catalog, path=previous.path)
        self.source_settings.connections = dict(previous.connections)
        self.manager = self.source_settings
        try:
            self.source_settings.sync()
        except (OSError, ValueError, TypeError) as exc:
            i18n.value_label(self.operation_status, str(exc), "")
        if not refresh:
            self._populated = False
        elif self._populated:
            self.refresh()

    def _user_library(self) -> UserReferenceLibraryDialog:
        if self._user_library_dialog is None:
            self._user_library_dialog = UserReferenceLibraryDialog(
                UserReferenceStore(user_reference_root()), self, reference_lane=self._reference_lane,
            )
            self._user_library_dialog.libraryChanged.connect(self._user_library_changed)
        return self._user_library_dialog

    def reference_io_busy(self) -> bool:
        return self._user_library_dialog is not None and self._user_library_dialog.reference_io_busy()

    def add_reference(self, *, payload=None) -> None:
        self._user_library().add_reference(payload=payload)

    def manage_user_library(self) -> UserReferenceLibraryDialog:
        dialog = self._user_library()
        dialog.refresh()
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        return dialog

    def _user_library_changed(self) -> None:
        self.sourcesChanged.emit()
        self.refresh()

    def selected_source_name(self) -> str | None:
        row = self.source_table.currentRow()
        item = self.source_table.item(row, 0) if row >= 0 else None
        if item is None:
            return None
        return str(item.data(Qt.ItemDataRole.UserRole) or item.text())

    def _build_source_card(
        self, status: SourceStatus, selected_package: str | None, *, inspect: bool = True,
    ) -> SourceActionCard:
        row = self.source_settings.row(status, inspect=inspect)
        name = row.name
        descriptor = self.catalog.descriptor(name)
        card = SourceActionCard(name, row.description)
        card.preferred_package = selected_package
        if name == USER_LIBRARY_NAME:
            card.add_action("add_reference", "Add reference…", self.add_reference)
            card.add_action("manage", "Manage…", self.manage_user_library)
            return card
        for index, package in enumerate(row.packages):
            card.packages.addItem(package_label(package), package.key)
            i18n.watch(card.packages, ("package", index),
                       lambda obj, i=index, p=package: obj.setItemText(i, package_label(p)), initial=False)
        if row.packages:
            card.packages.setCurrentIndex(max(0, card.packages.findData(selected_package)))
            card.packages.show()
        def browser_download():
            package = card.packages.currentData()
            if name == "RRUFF":
                self._show_rruff_guide(package).open_browser()
            else:
                QDesktopServices.openUrl(QUrl(db.archive_url(name, package)))

        callbacks = {
            "browser_zip": browser_download,
            "install_zip": lambda: self._install_file(name, card.packages.currentData(), self),
            "install_rds": lambda: self._install_file(name, card.packages.currentData(), self),
            "update": lambda: self.updateRequested.emit(name, str(card.packages.currentData() or "")),
            "build_index": lambda: self.buildIndexRequested.emit(name),
            "clear": lambda: self._request_clear_cache(name),
            "clear_index": lambda: self._request_clear_index(name),
            "website": lambda: QDesktopServices.openUrl(QUrl(row.website)),
            "edit": lambda: self._configure_rest_library(descriptor.rest_connection, name),
            "disconnect": lambda: self._disconnect_library(name),
        }
        for operation in row.operations:
            card.add_action(operation.id, operation.label, callbacks[operation.id], available=operation.available)
        if not card.actions:
            hint = i18n.label("Use Refresh to check database status and actions." if not inspect else
                              "No local management actions.")
            hint.setWordWrap(True)
            card.grid.addWidget(hint, 3, 0, 1, 2)
        return card

    def _apply_operation_state(self) -> None:
        self.cancel_operation_button.setVisible(self._operation_running)
        for button in (
            self.refresh_sources_button, self.source_filter, self.add_url_button, self.add_rest_button,
            self.add_user_library_button, self.add_folder_library_button,
        ):
            button.setEnabled(not self._operation_running)
        for card in self.source_action_cards.values():
            card.set_busy(self._operation_running)
        for toggle in self.source_checkboxes.values():
            toggle.setEnabled(not self._operation_running)

    def _confirm(self, title: str, message: str) -> bool:
        return QMessageBox.question(
            self,
            title,
            message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes

    def _request_clear_cache(self, name: str) -> None:
        if self._confirm(i18n.tr("Clear source cache"), i18n.tr("Delete downloaded cache files for {name}?").format(name=source_name(name))):
            self.clearCacheRequested.emit(name)

    def _request_clear_index(self, name: str) -> None:
        if self._confirm(i18n.tr("Clear line index"), i18n.tr("Delete the derived line index for {name}?").format(name=source_name(name))):
            self.clearIndexRequested.emit(name)

    def _install_file(self, name, package, parent):
        rds = name == "OpenSpecy"
        title = i18n.tr("Install from RDS…" if rds else "Install from ZIP…")
        path, _ = QFileDialog.getOpenFileName(parent, title, "", "RDS (*.rds *.RDS)" if rds else "ZIP (*.zip)")
        if path:
            self.installZipRequested.emit(name, package, path)

    def _show_rruff_guide(self, package, warning=""):
        if self._rruff_dialog is None:
            guide = db.RruffGuide(package or db.SOURCES[0].package)
            self._rruff_dialog = RruffDownloadDialog(self, guide, warning)
            self._rruff_dialog.finished.connect(lambda: setattr(self, "_rruff_dialog", None))
            self._rruff_dialog.open()
        return self._rruff_dialog

    def _end_progress(self, message=""):
        if self._progress is not None:
            dialog, self._progress = self._progress, None
            dialog.reset()
            dialog.deleteLater()
        warning = db.download_warning(message)
        if db.manual_download_needed(message):
            card = self.source_action_cards.get("RRUFF")
            package = card.packages.currentData() if card else None
            self._show_rruff_guide(package, warning)
        elif warning:
            QMessageBox.warning(self, i18n.tr("Spectroscopy databases"), warning)

    def set_operation_pending(self, name: str, operation: str) -> None:
        labels = {
            "update": "Updating",
            "install_zip": "Checking and installing archive",
            "install_rds": "Reading RDS",
            "clear": "Clearing cache",
            "build_index": "Building line index",
            "clear_index": "Clearing line index",
        }
        self._operation_running = True
        text = (i18n.tr(db.DOWNLOADING).format(name=name) if operation == db.OPERATION
                else f"{i18n.tr(labels.get(operation, operation))} · {source_name(name)}…")
        if operation == "progress":
            text = name
        if operation in ("update", "install_zip", "install_rds", "build_index", db.OPERATION, "progress"):
            if self._progress is None:
                self._progress = QProgressDialog(text, i18n.tr("Cancel"), 0, 0, self._rruff_dialog or self.window())
                self._progress.setWindowTitle(i18n.tr("Spectroscopy databases"))
                self._progress.setMinimumWidth(420)
                self._progress.setWindowModality(Qt.WindowModality.WindowModal)
                self._progress.canceled.connect(self.cancelOperationRequested.emit)
                self._progress.show()
            self._progress.setLabelText(text)
        i18n.value_label(self.operation_status, text, "")
        self._apply_operation_state()

    def set_operation_succeeded(self, name: str, operation: str, message: str = "") -> None:
        self._operation_running = False
        self._end_progress(message)
        if name == "RRUFF" and operation == "install_zip" and self._rruff_dialog is not None:
            self._rruff_dialog.accept()
        self.refresh()
        if operation == db.OPERATION:
            self.sourcesChanged.emit()
        i18n.value_label(self.operation_status, message or f"{source_name(name)} · {i18n.tr('Completed')}", "")

    def set_operation_failed(self, name: str, operation: str, message: str) -> None:
        self._operation_running = False
        if operation == "update" and (name in db.EXTRA or any(item.name == name for item in db.SOURCES)):
            message = db.retry_message(name)
        elif operation != db.OPERATION:
            message = f"{source_name(name)} · {i18n.tr(message)}"
        if name == "RRUFF" and operation == "install_zip" and self._rruff_dialog is not None:
            self._rruff_dialog.show_status(message)
        i18n.value_label(self.operation_status, message, "")
        self._apply_operation_state()
        self._end_progress(message)

    def set_operation_cancelled(self, name: str, operation: str) -> None:
        self._end_progress()
        self._operation_running = False
        if operation == db.OPERATION:
            i18n.value_label(self.operation_status, "", "Download cancelled")
        else:
            i18n.value_label(self.operation_status, f"{source_name(name)} · {i18n.tr('Cancelled')}", "")
        self._apply_operation_state()

    def _set_search_source(self, name: str, enabled: bool) -> None:
        self.source_settings.set_enabled(name, enabled, document=self.document)
        self.sourcesChanged.emit()

    def _choose_user_library(self) -> None:
        path, _filter = QFileDialog.getOpenFileName(self, i18n.tr("Add spectroscopy library"), "", i18n.tr("CSV libraries (*.csv);;All files (*)"))
        if path:
            self._connect(SourceConnection("csv", path))

    def _choose_folder_library(self) -> None:
        path = QFileDialog.getExistingDirectory(self, i18n.tr("Add spectroscopy folder"))
        if path:
            self._connect(SourceConnection("folder", path))

    def _saved_connections(self, key: str) -> list:
        if self.settings is None:
            return []
        try:
            values = json.loads(self.settings.value(key, "[]", type=str))
        except (ValueError, TypeError):
            return []
        return values if isinstance(values, list) else []

    def _restore_source_settings(self) -> None:
        try:
            urls = self._saved_connections(_REMOTE_LIBRARIES_SETTING)
            rest = self._saved_connections(_REST_LIBRARIES_SETTING)
            if urls or rest:
                self.source_settings.migrate_legacy(urls, rest)
            self.source_settings.sync()
        except (OSError, ValueError, TypeError) as exc:
            i18n.value_label(self.operation_status, str(exc), "")

    def _connect(self, connection, *, replace_name=None):
        try:
            name = self.source_settings.connect(connection, replace_name=replace_name)
        except (OSError, ValueError, TypeError) as exc:
            i18n.value_label(self.operation_status, str(exc), "")
            return
        message = ("Catalog connected. Download it, build the index, then tick to use it in search."
                   if connection.kind in ("json", "rest") else "Library connected.")
        self._show_connected_library(name, message)

    def _choose_url_library(self) -> None:
        url, accepted = QInputDialog.getText(
            self, i18n.tr("Add spectroscopy catalog"), i18n.tr("Direct HTTPS URL of a Raman JSON catalog:"),
        )
        if accepted:
            self._connect(SourceConnection("json", url))

    def _choose_rest_library(self) -> None:
        self._configure_rest_library()

    def _configure_rest_library(self, config: RestConnection | None = None, name: str | None = None) -> None:
        dialog = RestConnectionDialog(self, config)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        connection = dialog.connection
        dialog.deleteLater()
        if not accepted or connection is None:
            return
        from dataclasses import asdict

        fields = asdict(connection)
        fields.pop("url")
        self._connect(SourceConnection("rest", connection.url, tuple(fields.items())), replace_name=name)

    def _show_connected_library(self, name: str, message: str) -> None:
        group = self.source_filter.findData("user")
        if self.source_filter.currentIndex() != group:
            self.source_filter.setCurrentIndex(group)
        else:
            self.refresh()
        for row in range(self.source_table.rowCount()):
            if self.source_table.item(row, 0).data(Qt.ItemDataRole.UserRole) == name:
                self.source_table.selectRow(row)
                break
        i18n.value_label(self.operation_status, "", message)
        self.sourcesChanged.emit()

    def _disconnect_library(self, name: str) -> None:
        if self._confirm(i18n.tr("Disconnect library"),
                         i18n.tr("Remove this source from Finder? Downloaded cache files will be kept.")):
            try:
                self.source_settings.disconnect(name)
            except (OSError, ValueError) as exc:
                i18n.value_label(self.operation_status, str(exc), "")
                return
            self.refresh()
            i18n.value_label(self.operation_status, "", "Library disconnected. Downloaded files were kept.")
            self.sourcesChanged.emit()

