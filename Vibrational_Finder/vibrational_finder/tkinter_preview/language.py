"""Bind only declared captions. Tree item data, input and selection are not UI labels."""
import tkinter as tk

from vibrational_finder.interface_model.language import bind, tr


def watch(widget, key, render, *, initial=True):
    def refresh(obj):
        try:
            if not obj.winfo_exists():
                return
        except tk.TclError:  # Tcl interpreter has already closed.
            return
        render(obj)
    return bind(widget, key, refresh, initial=initial)


def caption(widget, key):
    return watch(widget, "text", lambda obj: obj.configure(text=tr(key)))


def menu_label(menu, key):
    index = menu.index("end")
    watch(menu, ("entry", index), lambda obj: obj.entryconfigure(index, label=tr(key)))


def heading(table, column, key):
    watch(table, ("heading", column), lambda obj: obj.heading(column, text=tr(key)))


def choices(combo, keys):
    def refresh(obj):
        index = obj.current()
        obj.configure(values=[tr(item) for item in keys])
        if index >= 0:
            obj.current(index)
    return watch(combo, "values", refresh)
