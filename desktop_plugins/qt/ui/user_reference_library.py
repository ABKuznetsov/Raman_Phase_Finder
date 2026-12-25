from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QMessageBox,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from vibrational_finder.ui import language as i18n
from vibrational_finder.cancellation import checkpoint
from vibrational_finder.interface_model.reference_authoring import ReferenceCardDraft
from vibrational_finder.services.reference_card_io import provenance_label, read_reference_card
from vibrational_finder.services.local_reference_catalog import LocalReferenceCatalog
from vibrational_finder.services.reference_formats import list_reference_file_formats
from vibrational_finder.services.user_reference_store import UserReferenceStore
from vibrational_finder.raman_product import is_infrared_card
from vibrational_finder.ui.background_task import BackgroundTaskLane
from vibrational_finder.ui.reference_card_editor import ReferenceCardEditorDialog
from vibrational_finder.ui.reference_editor import ReferenceEditorDialog, _ALL_FILES, _ReferenceCardFileDialog, _reference_import_option


class UserReferenceLibraryDialog(_ReferenceCardFileDialog):
    libraryChanged = Signal()

    def __init__(
        self, store: UserReferenceStore, parent: QWidget | None = None, *, reference_lane: BackgroundTaskLane | None = None,
    ) -> None:
        super().__init__(parent, reference_lane=reference_lane)
        self.store = store
        self.catalog = LocalReferenceCatalog(store=store)
        self.cards: dict[str, dict] = {}
        i18n.caption(self, "Raman User Library", "setWindowTitle")
        self.resize(720, 440)
        layout = QVBoxLayout(self)
        self.summary = QLabel()
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.summary.setWordWrap(True)
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.summary)

        controls = QHBoxLayout()
        self.add_button = i18n.caption(QPushButton(), "Create reference…")
        self.edit_button = i18n.caption(QPushButton(), "Edit…")
        self.import_button = i18n.caption(QPushButton(), "Import card…")
        self.export_button = i18n.caption(QPushButton(), "Export card…")
        for button, handler in (
            (self.add_button, self.add_reference), (self.edit_button, self._edit_selected),
            (self.import_button, self._import_card), (self.export_button, self._export_selected),
        ):
            controls.addWidget(button)
            button.clicked.connect(handler)
        controls.addStretch(1)
        close = i18n.caption(QPushButton(), "Close")
        close.clicked.connect(self.close)
        controls.addWidget(close)
        layout.addLayout(controls)

        self.table = QTableWidget(0, 4)
        i18n.headers(self.table, ("Reference", "Formula", "Bands", "Source"))
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._update_actions)
        self.table.itemDoubleClicked.connect(lambda _item: self._edit_selected())
        layout.addWidget(self.table)
        self.refresh()

    def reference_io_busy(self) -> bool:
        return super().reference_io_busy() or any(
            editor.reference_io_busy() for editor in self.findChildren(ReferenceEditorDialog)
        )

    def refresh(self, select_id: str | None = None, *, select_key=None) -> None:
        select_id = select_id or self._selected_id()
        try:
            self.cards = {key: card for key, card in self.store.cards().items() if not is_infrared_card(card)}
            self.summary.setText(f"{len(self.cards)} references · {self.store.path}")
        except (OSError, ValueError) as exc:
            self.cards = {}
            self.summary.setText(f"Could not open {self.store.path}: {exc}")
        self.table.clearContents()
        self.table.setRowCount(len(self.cards))
        for row, (card_id, payload) in enumerate(self.cards.items()):
            metadata = payload.get("metadata") or {}
            band_count = sum(item.get("position_cm1") not in (None, "") for item in payload.get("bands") or [])
            for column, value in enumerate((
                metadata.get("name") or metadata.get("formula") or "Untitled reference", metadata.get("formula") or "",
                band_count, provenance_label(payload),
            )):
                item = QTableWidgetItem(str(value))
                if column == 0:
                    item.setData(Qt.ItemDataRole.UserRole, card_id)
                self.table.setItem(row, column, item)
            selected = card_id == select_id if select_key is None else self.catalog.user_key(card_id) == select_key
            if selected:
                self.table.selectRow(row)
        self._update_actions()

    def _selected_id(self) -> str | None:
        selected = self.table.selectedItems()
        if not selected:
            return None
        item = self.table.item(selected[0].row(), 0)
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _update_actions(self) -> None:
        selected = self._selected_id() in self.cards
        self.edit_button.setEnabled(selected)
        self.export_button.setEnabled(selected)

    def add_reference(self, *, payload=None) -> None:
        self._open_editor(None, payload=payload)

    def _edit_selected(self) -> None:
        card_id = self._selected_id()
        if card_id in self.cards:
            self._open_editor(card_id)

    def _open_editor(self, card_id: str | None, *, payload=None) -> None:
        if self.reference_io_busy():
            return
        original = self.cards.get(card_id) if card_id is not None else None
        try:
            snapshot = self.catalog.open_user_edit(self.catalog.user_edit_target(card_id, original)) if original else None
            draft = ReferenceCardDraft(snapshot, payload=payload)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, i18n.tr("Invalid reference"), i18n.tr(str(exc)))
            self.refresh()
            return
        editor = ReferenceCardEditorDialog(self, draft, save=self.catalog.save_user_card, reference_lane=self._reference_lane)
        try:
            if editor.exec() != QDialog.DialogCode.Accepted:
                return
            self.refresh(select_key=editor.saved.key)
            self.libraryChanged.emit()
        finally:
            editor.deleteLater()

    def _import_card(self) -> None:
        if self.reference_io_busy():
            return
        formats = tuple(item for item in list_reference_file_formats() if item.info.can_import)
        filters = ";;".join((*[item.file_filter for item in formats], _ALL_FILES))
        name, selected = QFileDialog.getOpenFileName(self, "Import reference card", "", filters)
        if not name:
            return
        try:
            path = Path(name)
            option = _reference_import_option(formats, path, selected)
            if option is not None and option.entry is not None:
                store = self.store

                def import_card() -> str:
                    payload = option.read(path)
                    checkpoint()
                    return store.save(payload, migrate=False)

                self._start_reference_file_job(import_card, self._card_saved, error_title=i18n.tr("Reference import failed"))
                return
            payload = option.read(path) if option is not None else read_reference_card(path)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, i18n.tr("Reference import failed"), str(exc))
            return
        self._save(payload)

    def _save(self, payload: dict, *, card_id: str | None = None) -> None:
        try:
            if is_infrared_card(payload):
                raise ValueError("This reference card is infrared; this application supports Raman only.")
            saved_id = self.store.save(payload, card_id=card_id)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, i18n.tr("Reference save failed"), str(exc))
            return
        self._card_saved(saved_id)

    def _card_saved(self, saved_id: str) -> None:
        self.refresh(saved_id)
        self.libraryChanged.emit()

    def _export_selected(self) -> None:
        if self.reference_io_busy():
            return
        card = self.cards.get(self._selected_id())
        if card is None:
            return
        formats = tuple(item for item in list_reference_file_formats() if item.info.can_export)
        name, selected = QFileDialog.getSaveFileName(
            self, i18n.tr("Export reference card"), "raman_reference", ";;".join(item.file_filter for item in formats),
        )
        if not name:
            return
        try:
            entered = Path(name)
            suffix = entered.suffix.lower()
            option = next((item for item in formats if item.file_filter == selected), None)
            if option is None:
                option = next((item for item in formats if item.info.suffix == (suffix or ".rref")), None)
            if option is None:
                raise ValueError("Choose one of the listed reference export formats.")
            expected = option.info.suffix
            if option.entry is not None and suffix and suffix != expected:
                raise ValueError(f"Use the {expected} extension for the selected format.")
            target = entered if suffix == expected else entered.with_suffix(expected)
            if target.resolve() == self.store.path.resolve():
                raise ValueError("Choose a different file from the user library.")
            if option.entry is not None:
                if target.exists() or target.is_symlink():
                    raise ValueError(f"{target.name} already exists. Choose a new filename.")

                def export_card() -> Path:
                    try:
                        return option.write(target, card)
                    except FileExistsError as exc:
                        raise ValueError(f"{target.name} already exists. Choose a new filename.") from exc

                self._start_reference_file_job(export_card, lambda _: None, error_title=i18n.tr("Reference export failed"))
                return
            if target != entered and target.exists():
                raise ValueError(f"{target.name} already exists. Select that exact filename to replace it.")
            option.write(target, card, overwrite=target == entered)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, i18n.tr("Reference export failed"), str(exc))
