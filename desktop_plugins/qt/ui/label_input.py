"""Inline formula shortcuts for editable captions."""
import sys

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QInputDialog, QLineEdit

from vibrational_finder.interface_model.label_input import MAC_KEYS, index_character
from vibrational_finder.interface_model.language import tr


class _IndexFilter(QObject):
    def eventFilter(self, field, event):
        if event.type() not in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress) or field.isReadOnly():
            return False
        flags = Qt.KeyboardModifier
        mac = sys.platform == "darwin"
        mods = event.modifiers()
        if not (mods & flags.AltModifier or mac and mods & flags.ControlModifier):
            return False
        code = event.key()
        key = chr(code) if 0 < code < 128 else ""
        if mac:
            key = MAC_KEYS.get(event.nativeVirtualKey(), key)
        char = index_character(key, bool(mods & flags.ShiftModifier))
        if not char:
            return False
        event.accept()
        if event.type() == QEvent.Type.KeyPress:
            field.insert(char)
        return True


def enable_indices(field):
    field.installEventFilter(_IndexFilter(field))
    field.setToolTip(tr("⌘ or ⌥ + digit, =, − for subscripts. Add Shift for superscripts."
                        if sys.platform == "darwin" else "Alt + digit, =, − for subscripts. Add Shift for superscripts."))


def ask_caption(parent, title, prompt, *, text):
    dialog = QInputDialog(parent)
    dialog.setWindowTitle(tr(title))
    dialog.setLabelText(tr(prompt))
    dialog.setTextValue(text)
    enable_indices(dialog.findChild(QLineEdit))
    accepted = bool(dialog.exec())
    value = dialog.textValue()
    dialog.deleteLater()
    return value, accepted
