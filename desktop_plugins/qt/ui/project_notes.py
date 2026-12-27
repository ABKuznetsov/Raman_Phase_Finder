"""One note for the currently selected project tree object."""
from PySide6.QtCore import Qt, QSignalBlocker, QTimer
from PySide6.QtWidgets import QPlainTextEdit, QSplitter, QStyle, QPushButton, QVBoxLayout, QFrame
from PySide6.QtGui import QIcon

from vibrational_finder.interface_model.project_tree_edit import NOTE_TITLES
from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.project_tree_commands import set_project_note
from .language import tr, watch


class ProjectNotes(QSplitter):
    def __init__(self, tree, document):
        super().__init__(Qt.Orientation.Vertical)
        self.setObjectName("projectNotes")
        self.tree, self.document_model = tree, document
        self.target = self.owner = None
        self.saved = ""
        self.setChildrenCollapsible(False)
        self.setHandleWidth(6)
        self.setMinimumWidth(0)
        self.timer = QTimer(self, singleShot=True, interval=650)
        self.timer.timeout.connect(self.flush)

        self.addWidget(tree)
        self.panel = QFrame()
        self.panel.setObjectName("notePanel")
        self.addWidget(self.panel)
        lower = QVBoxLayout(self.panel)
        lower.setContentsMargins(1, 1, 1, 1)
        lower.setSpacing(0)
        self.toggle = QPushButton()
        self.toggle.setObjectName("noteTitle")
        self.toggle.setCheckable(True)
        self.toggle.setChecked(True)
        lower.addWidget(self.toggle)
        self.editor = QPlainTextEdit()
        self.editor.setObjectName("treeNote")
        self.editor.setTabChangesFocus(True)
        self.editor.setMinimumHeight(40)
        lower.addWidget(self.editor)
        self.toggle.toggled.connect(self._toggle)
        self._ratio = .28
        self.setSizes([720, 280])
        self.editor.textChanged.connect(lambda: self.timer.start())
        tree.selectionModel().currentChanged.connect(self.sync)
        watch(self, "notes", lambda panel: panel._translate())

    def _toggle(self, opened):
        if opened:
            self.panel.setMaximumHeight(16777215)
            self.editor.show()
            self.setSizes([round(1000 * (1 - self._ratio)), round(1000 * self._ratio)])
        else:
            self.flush()
            heights = self.sizes()
            if sum(heights):
                self._ratio = heights[1] / sum(heights)
            self.editor.hide()
            self.panel.setMaximumHeight(self.toggle.sizeHint().height() + 2)
        self._translate()

    def _translate(self):
        title = tr(NOTE_TITLES[self.target.kind] if self.target else "Notes")
        self.toggle.setText(("▾  " if self.toggle.isChecked() else "▸  ") + title)
        self.editor.setPlaceholderText(tr("Write a note…"))

    def flush(self):
        self.timer.stop()
        if not self.target or self.owner is not self.document_model.state:
            return
        text = self.editor.toPlainText()
        if text != self.saved:
            if set_project_note(self.document_model, self.target, text):
                self._icon(self.target.kind, self.target.id, bool(text.strip()))
            self.saved = text

    def _icon(self, kind, key, present):
        tree = self.tree
        item = (tree.topLevelItem(0) if kind == "project" else
                (tree._series_items if kind == "series" else tree._spectrum_items).get(key))
        if item is not None:
            with QSignalBlocker(tree):
                item.setIcon(0, self.style().standardIcon(QStyle.StandardPixmap.SP_FileIcon) if present else QIcon())

    def rebuilt(self):
        state = self.document_model.state
        for name in state.tree_notes:
            kind, _, key = name.partition(":")
            self._icon(kind, key, True)
        self.sync()

    def sync(self, *_):
        if self.tree._updating:
            return
        self.flush()
        state = self.document_model.state
        item = self.tree.currentItem()
        kind, key = item.data(0, Qt.ItemDataRole.UserRole) if item else ("", "")
        target = ArtifactRef(kind, key) if kind in NOTE_TITLES else None
        text = state.tree_notes.get(f"{kind}:{key}", "")
        if self.owner is not state or self.target != target or self.saved != text:
            self.owner, self.target, self.saved = state, target, text
            with QSignalBlocker(self.editor):
                self.editor.setPlainText(text)
        self.editor.setEnabled(target is not None)
        self._translate()
