"""Render the shared plot fields with Tk controls."""

import tkinter as tk
from tkinter import colorchooser, ttk

from vibrational_finder.interface_model.plot_appearance import FACTORY_PLOT_APPEARANCE, appearance_form_values
from vibrational_finder.plot_appearance_preferences import default_plot_appearance, save_plot_defaults
from vibrational_finder.interface_model.language import tr
from .language import caption


class PlotSettingsDialog(tk.Toplevel):
    def __init__(self, desktop, stored):
        super().__init__(desktop.root)
        self.desktop = desktop
        self.title(tr("Plot settings"))
        self.transient(desktop.root)
        self.geometry("650x670")
        self.minsize(400, 320)
        self._values = {}
        self.variables = {}
        self.controls = {}
        tabs = ttk.Notebook(self)
        tabs.pack(fill="both", expand=True, padx=10, pady=10)
        for label, sections in desktop.presentation.spec.plot_appearance:
            frame = ttk.Frame(tabs)
            tabs.add(frame, text=tr(label))
            body = self._scroll_form(frame)
            for title, fields in sections:
                group = ttk.LabelFrame(body, text=tr(title), padding=(10, 6))
                group.pack(fill="x", padx=(0, 8), pady=4)
                group.columnconfigure(1, weight=1)
                for row, field in enumerate(fields):
                    self._add_field(group, row, field)
        actions = ttk.Frame(self)
        actions.pack(fill="x", padx=10, pady=(0, 10))
        for label, callback in (
            ("Reset view", lambda: self._submit({**FACTORY_PLOT_APPEARANCE, **default_plot_appearance()})),
            ("Save as default", self._save_default),
            ("Factory reset", lambda: self._submit(dict(FACTORY_PLOT_APPEARANCE))),
            ("Close", self.destroy),
        ):
            caption(ttk.Button(actions, command=callback), label).pack(side="left", padx=(0, 5))
        self.notice = ttk.Label(self, wraplength=595)
        self.notice.pack(anchor="w", padx=10)
        self.bind("<Escape>", lambda _: self.destroy())
        self.set_settings(stored)

    def _scroll_form(self, parent):
        canvas = tk.Canvas(parent, highlightthickness=0, background=self.desktop.root.cget("background"))
        bar = ttk.Scrollbar(parent, command=canvas.yview)
        canvas.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        body = ttk.Frame(canvas)
        window = canvas.create_window(0, 0, window=body, anchor="nw")
        body.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window, width=event.width))

        def wheel(event):
            if event.widget.winfo_toplevel() is not self or not canvas.winfo_ismapped():
                return
            direction = -1 if event.num == 4 or event.delta > 0 else 1
            canvas.yview_scroll(direction * 3, "units")
            return "break"

        for event in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.bind(event, wheel, add="+")
        return body

    def _add_field(self, group, row, field):
        caption(ttk.Label(group), field.label).grid(row=row, column=0, sticky="w", padx=(0, 10), pady=3)
        if isinstance(field.default, bool):
            variable = tk.BooleanVar(group)
            control = ttk.Checkbutton(group, variable=variable, command=lambda: self._edit(field, variable.get()))
        else:
            variable = tk.StringVar(group)
            if field.choices:
                control = ttk.Combobox(group, textvariable=variable, state="readonly",
                                       values=tuple(tr(label) for _, label in field.choices))
                control.bind("<<ComboboxSelected>>", lambda _: self._edit(field, field.choices[control.current()][0]))
            else:
                if field.bounds:
                    minimum, maximum, step = field.bounds
                    control = ttk.Spinbox(group, textvariable=variable, from_=minimum, to=maximum,
                                          increment=step, command=lambda: self._edit(field, variable.get()))
                else:
                    control = ttk.Entry(group, textvariable=variable)
                    if not field.color:
                        from .label_input import enable_indices
                        enable_indices(control)
                control.bind("<Return>", lambda _: self._edit(field, variable.get()))
                control.bind("<FocusOut>", lambda _: self._edit(field, variable.get()))
        if field.color:
            caption(ttk.Button(group, command=lambda: self._pick_color(field, variable.get())), "Color").grid(
                row=row, column=2, sticky="w", padx=(5, 0))
        control.grid(row=row, column=1, sticky="ew", pady=3)
        self.variables[field.key] = variable
        self.controls[field.key] = field, control

    def _pick_color(self, field, value):
        try:
            initial = field.parse(value) or "#d81b60"
        except ValueError:
            initial = field.default or "#d81b60"
        _, color = colorchooser.askcolor(initialcolor=initial, parent=self)
        if color:
            self._edit(field, color)

    def _edit(self, field, value):
        if not self.winfo_exists():
            return
        try:
            value = field.parse(value)
        except (ValueError, TypeError):
            self.notice.configure(text=tr("Invalid value for {field}.").format(field=tr(field.label)))
            self._set_field(field, self._values[field.key])
            return
        if self._values[field.key] != value:
            self._submit({field.key: value})

    def _submit(self, changes):
        self.notice.configure(text="")
        if not self.desktop.edit_plot_appearance(changes):
            self.set_settings(self._values)

    def _set_field(self, field, value):
        _, widget = self.controls[field.key]
        if field.choices:
            widget.current(next(i for i, (key, _) in enumerate(field.choices) if key == value))
        else:
            self.variables[field.key].set(value)

    def set_settings(self, settings):
        self._values = appearance_form_values(settings)
        for key, value in self._values.items():
            self._set_field(self.controls[key][0], value)
        for key in ("custom_aspect_width", "custom_aspect_height"):
            self.controls[key][1].state(["!disabled" if self._values["aspect_mode"] == "Custom" else "disabled"])

    def _save_default(self):
        try:
            save_plot_defaults(self._values)
        except OSError as exc:
            self.notice.configure(text=str(exc))
