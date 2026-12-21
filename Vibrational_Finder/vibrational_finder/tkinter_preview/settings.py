"""Native Tk preferences. Nothing is committed until Save."""
import tkinter as tk
from tkinter import messagebox, ttk

from vibrational_finder.apps.interface_settings import (
    InterfaceSettings, MIN_SCALE, MAX_SCALE, SCALE_LABELS, Scale,
)
from vibrational_finder.interface_model.language import tr
from . import appearance
from .language import caption, watch


class InterfaceDialog(tk.Toplevel):
    def __init__(self, desktop):
        super().__init__(desktop.root)
        self.transient(desktop.root)
        self.desktop = desktop
        self.model = InterfaceSettings()
        self.bind("<Escape>", lambda _: self.destroy())
        self.bind("<Return>", lambda _: self.save())
        self.columnconfigure(0, weight=1)
        outer = ttk.Frame(self, padding=(18, 14))
        outer.grid(sticky="ew")
        outer.columnconfigure(0, weight=1)
        caption(ttk.Label(outer, font=("Segoe UI", -21, "bold")), "Desktop interface").grid(sticky="w")
        fields = ttk.Frame(outer, style="Frame.TFrame", padding=14)
        fields.grid(sticky="ew", pady=12)
        fields.columnconfigure(1, weight=1, minsize=245)
        self.language = ttk.Combobox(fields, state="readonly", values=tuple(self.model.languages))
        self.language.current(tuple(self.model.languages.values()).index(self.model.russian))
        self.frontend = ttk.Combobox(fields, state="readonly", values=tuple(self.model.frontends.values()))
        self.frontend.current(tuple(self.model.frontends).index(self.model.frontend))
        for row, label, box in ((0, "Language", self.language), (1, "Shell", self.frontend)):
            caption(ttk.Label(fields), label).grid(row=row, column=0, sticky="w")
            box.grid(row=row, column=1, columnspan=2, sticky="e", pady=4)
        note = ttk.Label(fields, style="Muted.TLabel", wraplength=485, text=self.model.note(self.model.frontend))
        watch(self, "settings", lambda obj: obj._refresh_language(note), initial=False)
        self.title(tr("Settings") + " · Raman")
        note.grid(row=2, column=0, columnspan=3, sticky="w", pady=(5, 12))
        self.frontend.bind("<<ComboboxSelected>>", lambda _: note.configure(text=self.model.note(self._shell())))
        self.values = {}
        self.sliders = {}
        for row, (key, label) in enumerate(SCALE_LABELS.items(), 3):
            caption(ttk.Label(fields), label).grid(row=row, column=0, sticky="w")
            value = self.values[key] = tk.StringVar(self, str(getattr(self.model.scale, key)))
            slider = self.sliders[key] = ttk.Scale(fields, from_=MIN_SCALE, to=MAX_SCALE,
                                                   value=int(value.get()), command=lambda x, v=value: v.set(round(float(x))))
            slider.grid(row=row, column=1, sticky="ew", padx=15, pady=8)
            spin = ttk.Spinbox(fields, from_=MIN_SCALE, to=MAX_SCALE, width=6, textvariable=value, justify="right")
            spin.grid(row=row, column=2, sticky="e")
            ttk.Label(fields, text=" %").grid(row=row, column=3)
            value.trace_add("write", self.preview)
        caption(ttk.Button(fields, command=self.reset), "Reset to 100%").grid(
            row=6, column=1, columnspan=3, sticky="e", pady=(6, 0))

        sample = ttk.Frame(outer, style="Frame.TFrame", padding=12)
        sample.grid(sticky="ew")
        self.example = caption(ttk.Label(sample), "Example")
        self.example.pack(side="left")
        self.cell = ttk.Label(sample, text="Si   ·   520.7 cm⁻¹   ·   14 820 a.u.")
        self.cell.pack(side="left", padx=15)
        self.example_button = caption(ttk.Label(sample, background=ttk.Style(self).lookup("TButton", "background")), "Fit")
        self.example_button.pack(side="right")
        self.preview()
        extra = ttk.Frame(outer)
        extra.grid(sticky="ew", pady=10)
        self.theme = tk.StringVar(self, desktop.preferences["theme"])
        self.grid_flag = tk.BooleanVar(self, desktop.preferences["grid"])
        for key, label in (("dark", "Dark"), ("light", "Light")):
            caption(ttk.Radiobutton(extra, value=key, variable=self.theme), label).pack(side="left", padx=4)
        caption(ttk.Checkbutton(extra, variable=self.grid_flag), "Plot grid").pack(side="right")
        actions = ttk.Frame(outer)
        actions.grid(sticky="ew", pady=(6, 0))
        caption(ttk.Button(actions, command=desktop.configure_components), "Configure components…").pack(side="left")
        save = caption(ttk.Button(actions, command=self.save), "Save")
        save.state(["selected"])
        save.pack(side="right")
        caption(ttk.Button(actions, command=self.destroy), "Cancel").pack(side="right", padx=6)

    def _refresh_language(self, note):
        self.title(tr("Settings") + " · Raman")
        self.model.refresh_language()
        self.language.configure(values=tuple(self.model.languages))
        self.language.current(tuple(self.model.languages.values()).index(self.model.russian))
        note.configure(text=self.model.note(self._shell()))

    def _shell(self):
        return tuple(self.model.frontends)[self.frontend.current()]

    def reset(self):
        for value in self.values.values():
            value.set("100")

    def scale_values(self):
        return Scale(**{key: int(value.get()) for key, value in self.values.items()})

    def preview(self, *_):
        try:
            scale = self.scale_values()
        except ValueError:
            return
        for key, slider in self.sliders.items():
            # Setting the underlying Tcl variable avoids invoking the slider callback again.
            slider.configure(value=getattr(scale, key))
        font = ("Segoe UI", -scale.pixels("text", 12))
        self.example.configure(font=(*font, "bold"))
        self.cell.configure(font=("Segoe UI", -scale.pixels("tables", 12)))
        self.example_button.configure(font=font, padding=(scale.pixels("buttons", 14), scale.pixels("buttons", 6)))

    def save(self):
        try:
            scale = self.scale_values()
        except ValueError:
            messagebox.showerror(self.title(), tr("Invalid interface scale."), parent=self)
            return
        options = {"theme": self.theme.get(), "grid": self.grid_flag.get()}
        try:
            self.model.save(self._shell(), self.model.languages[self.language.get()], scale)
            if options != self.desktop.preferences:
                appearance.save_preferences(**options)
        except (OSError, ValueError) as exc:
            messagebox.showerror(self.title(), str(exc), parent=self)
            return
        self.desktop.apply_settings(options, scale)
        self.destroy()
