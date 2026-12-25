"""Tk editor for the shared instrument list."""
import tkinter as tk
from tkinter import messagebox, ttk

from vibrational_finder.instruments import LASERS, Instruments, acquisition
from vibrational_finder.interface_model.language import tr


def instrument_dialog(parent, *, importing=False):
    win = tk.Toplevel(parent)
    win.title(tr("Measurement settings" if importing else "Instrument settings"))
    win.transient(parent)
    body = ttk.Frame(win, padding=16)
    body.pack(fill="both", expand=True)
    body.columnconfigure(1, weight=1)
    help_text = ("Applies to all selected spectra. Leave fields blank to keep file values."
                 if importing else "Enter a name and a default wavelength for quick selection during import.")
    ttk.Label(body, text=tr(help_text), wraplength=410).grid(row=0, columnspan=2, sticky="w", pady=(0, 10))
    name = tk.StringVar(win)
    laser = tk.StringVar(win)
    info = tk.StringVar(win)
    result = None
    for row, (title, var) in enumerate((("Instrument", name), ("Excitation wavelength (nm)", laser)), 1):
        ttk.Label(body, text=tr(title)).grid(row=row, column=0, sticky="w", padx=(0, 8))
        box = ttk.Combobox(body, textvariable=var, width=27)
        box.grid(row=row, column=1, sticky="ew", pady=4)
        if var is name:
            devices = box
        else:
            box.configure(values=LASERS)

    def clear():
        name.set("")
        laser.set("")
        devices.focus_set()

    def edited(*_):
        info.set("")
        remove.state(["!disabled" if name.get().strip() in store.items else "disabled"])

    def persist(delete=False):
        key = name.get().strip()
        if delete or key in store.items:
            prompt = "Delete this saved instrument?" if delete else "Update this saved instrument?"
            if not messagebox.askyesno(tr("Instruments"), tr(prompt), parent=win):
                return
        try:
            store.change(key, None if delete else laser.get())
        except (ValueError, OSError) as exc:
            info.set(tr(str(exc)))
            return
        devices.configure(values=sorted(store.items, key=str.casefold))
        name.set("" if delete else key)
        laser.set("" if delete else store.items[key])
        info.set(tr("Instrument deleted." if delete else "Instrument saved."))

    def submit():
        nonlocal result
        try:
            result = acquisition(name.get(), laser.get())
        except ValueError as exc:
            info.set(tr(str(exc)))
            return
        win.destroy()

    actions = ttk.Frame(body)
    actions.grid(row=3, columnspan=2, sticky="w", pady=(10, 4))
    save = ttk.Button(actions, text=tr("Save instrument"), command=persist)
    remove = ttk.Button(actions, text=tr("Delete"), command=lambda: persist(True))
    for button in (save, remove, ttk.Button(actions, text=tr("Clear fields"), command=clear)):
        button.pack(side="left", padx=2)
    ttk.Label(body, textvariable=info, wraplength=410).grid(row=4, columnspan=2, sticky="w")
    bottom = ttk.Frame(body)
    bottom.grid(row=5, columnspan=2, sticky="e", pady=(10, 0))
    ttk.Button(bottom, text=tr("Cancel" if importing else "Close"), command=win.destroy).pack(side="left")
    if importing:
        ttk.Button(bottom, text=tr("Import spectra"), command=submit, default="active").pack(side="left", padx=4)
        win.bind("<Return>", lambda _: submit())
    win.bind("<Escape>", lambda _: win.destroy())
    try:
        store = Instruments()
    except ValueError as exc:
        info.set(tr(str(exc)))
        save.state(["disabled"])
        remove.state(["disabled"])
    else:
        devices.configure(values=sorted(store.items, key=str.casefold))
        devices.bind("<<ComboboxSelected>>", lambda _: laser.set(store.items[name.get()]))
        name.trace_add("write", edited)
        laser.trace_add("write", edited)
        edited()
    devices.focus_set()
    win.grab_set()
    parent.wait_window(win)
    return result
