"""Formula input in Tk project and plot caption fields."""
from tkinter import simpledialog

from vibrational_finder.interface_model.label_input import MAC_KEYS, index_character


def enable_indices(field):
    mac = field.tk.call("tk", "windowingsystem") == "aqua"

    def insert(event):
        key = {"equal": "+", "plus": "+", "minus": "-", "underscore": "-"}.get(event.keysym, event.keysym)
        if mac:
            key = MAC_KEYS.get(event.keycode, key)
        elif event.state & 1 and len(event.char) == 1 and event.char in ")!@#$%^&*(":
            key = event.char
        char = index_character(key, event.state & 1)
        if char:
            if field.selection_present():
                field.delete("sel.first", "sel.last")
            field.insert("insert", char)
            return "break"

    for modifier in (("Command", "Option") if mac else ("Alt",)):
        field.bind(f"<{modifier}-KeyPress>", insert)


class _Caption(simpledialog._QueryString):
    def body(self, master):
        field = super().body(master)
        enable_indices(field)
        return field


def ask_caption(*args, **kwargs):
    return _Caption(*args, **kwargs).result
