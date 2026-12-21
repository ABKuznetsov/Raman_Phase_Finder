"""Apply shared language keys to Qt captions without recreating controls."""
from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import QDialogButtonBox, QLabel, QTableWidgetItem
from shiboken6 import isValid

from vibrational_finder.interface_model.language import bind, tr


def watch(widget, key, render, *, initial=True):
    return bind(widget, key, lambda obj: render(obj) if isValid(obj) else None, initial=initial)


def caption(widget, key, setter="setText", *args):
    return watch(widget, (setter, *args), lambda obj: getattr(obj, setter)(*args, tr(key)))


def label(key, parent=None, *, suffix=""):
    return watch(QLabel(parent), "label", lambda obj: obj.setText(tr(key) + suffix))


def value_label(widget, value, fallback):
    """Only the empty-state caption is a translation key, never the supplied value."""
    return watch(widget, "value", lambda obj: obj.setText(value or tr(fallback)))


def choice(combo, key, value, *, context=""):
    """Keep the original data and selection when a translated item changes."""
    index = combo.count()
    combo.addItem(tr(key, context=context), value)

    def update(obj):
        with QSignalBlocker(obj):
            if index < obj.count() and obj.itemData(index) == value:
                obj.setItemText(index, tr(key, context=context))
    watch(combo, ("choice", index), update, initial=False)


def standard_buttons(box):
    roles = QDialogButtonBox.StandardButton
    for role, key in ((roles.Save, "Save"), (roles.Cancel, "Cancel"), (roles.Close, "Close"),
                      (roles.Apply, "Apply"), (roles.Reset, "Reset"), (roles.Open, "Open")):
        button = box.button(role)
        if button is not None:
            caption(button, key)


def headers(table, keys):
    # Edit the header items in place. Never replace cell data or affect sorting.
    def refresh(view):
        for i, key in enumerate(keys):
            item = view.horizontalHeaderItem(i)
            if item is None:
                item = QTableWidgetItem()
                view.setHorizontalHeaderItem(i, item)
            item.setText(tr(key))
    return watch(table, "headers", refresh)


def header_tips(table, keys):
    def refresh(view):
        for i, key in enumerate(keys):
            view.horizontalHeaderItem(i).setToolTip(tr(key))
    return watch(table, "header_tips", refresh)
