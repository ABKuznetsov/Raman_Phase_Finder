"""Render the session's exact model choice, trace flags and per-phase controls."""

import tkinter as tk
from tkinter import ttk

from vibrational_finder.interface_model.phase_editor import fit_status, shape_label
from vibrational_finder.interface_model.phases import PHASE_ACTIONS
from vibrational_finder.plugin_api.frontend import PEAK_SHAPE, SAVE_PHASE_OUTPUT, SET_PHASE_DISPLAY
from .language import caption, watch


class PhaseControls(ttk.Frame):
    def __init__(self, parent, submit, export):
        super().__init__(parent)
        self.submit = submit
        self.editor = None
        self.actions = set()
        self.key = None
        self.flags = {}
        self.columnconfigure(1, weight=1)
        caption(ttk.Label(self), PHASE_ACTIONS[PEAK_SHAPE].label).grid(row=0, sticky="w")
        self.shape = ttk.Combobox(self, state="readonly", width=14)
        self.shape.grid(row=0, column=1, sticky="ew", pady=3)
        self.shape.bind("<<ComboboxSelected>>", self._choose_model)
        self.traces = ttk.Frame(self)
        self.traces.grid(row=1, columnspan=2, sticky="ew")
        caption(ttk.Label(self), "Phase").grid(row=2, sticky="w")
        self.phase = ttk.Combobox(self, state="readonly", width=14)
        self.phase.grid(row=2, column=1, sticky="ew", pady=4)
        self.phase.bind("<<ComboboxSelected>>", self._choose_phase)
        self.fields = ttk.Frame(self)
        self.fields.grid(row=3, columnspan=2, sticky="ew")
        self.status = ttk.Label(self, wraplength=286, justify="left")
        self.status.grid(row=4, columnspan=2, sticky="ew", pady=4)
        buttons = ttk.Frame(self)
        buttons.grid(row=5, columnspan=2, sticky="ew")
        self.save = caption(ttk.Button(buttons, command=lambda: submit(SAVE_PHASE_OUTPUT)),
                            PHASE_ACTIONS[SAVE_PHASE_OUTPUT].label)
        self.export = caption(ttk.Button(buttons, command=export), "Export figure…")
        for button in (self.save, self.export):
            button.pack(side="left", fill="x", expand=True)
        watch(self, "phase", lambda obj: obj._render(), initial=False)

    def destroy(self):
        self.flags.clear()
        super().destroy()

    def _choose_model(self, _event):
        model = self.editor.models[self.shape.current()]
        if not model.available or not self.submit(PEAK_SHAPE, parameters={"id": model.id, "version": model.version}):
            self._render()

    def _choose_phase(self, _event):
        self.key = self.editor.rows[self.phase.current()].key
        self._render()

    def _toggle(self, field, phase, var):
        params = {"field": field, "visible": var.get()}
        if phase is not None:
            params["phase"] = phase
        if not self.submit(SET_PHASE_DISPLAY, parameters=params):
            self._render()

    def _toggles(self, parent, controls, phase=None):
        for i, control in enumerate(controls):
            var = tk.BooleanVar(self, control.checked)
            button = ttk.Checkbutton(parent, variable=var, command=lambda k=control.field, v=var:
                                     self._toggle(k, phase, v))
            if phase is None and i >= 2:
                caption(button, control.label).grid(row=i - 1, columnspan=2, sticky="w")
            else:
                caption(button, control.label).grid(row=i // 2, column=i % 2, sticky="w", padx=(0, 5))
            self.flags[control.field] = (var, button)

    def _render(self):
        for panel in (self.traces, self.fields):
            for widget in panel.winfo_children():
                widget.destroy()
        self.flags.clear()
        e = self.editor
        self.shape.set("")
        self.phase.set("")
        self.status.configure(text="")
        if e is None:
            return
        self.shape.configure(values=[shape_label(m) for m in e.models])
        self.shape.current(next(i for i, m in enumerate(e.models) if (m.id, m.version) == e.selected))
        self._toggles(self.traces, e.traces)
        if e.rows:
            index = next((i for i, row in enumerate(e.rows) if row.key == self.key), 0)
            self.phase.configure(values=[f"{i + 1}. {row.name} ({row.bands})" for i, row in enumerate(e.rows)])
            self.phase.current(index)
            self.key = e.rows[index].key
            self._toggles(self.fields, e.rows[index].controls, self.key)
        if e.fitted or e.saved_output:
            self.status.configure(text=fit_status(e.removed, e.retained, e.ambiguous))
        self._enable()

    def _enable(self):
        self.shape.state(["!disabled" if PEAK_SHAPE in self.actions else "disabled"])
        self.phase.state(["!disabled" if self.editor and self.editor.rows else "disabled"])
        for _, button in self.flags.values():
            button.state(["!disabled" if SET_PHASE_DISPLAY in self.actions else "disabled"])
        self.save.state(["!disabled" if SAVE_PHASE_OUTPUT in self.actions else "disabled"])
        self.export.state(["!disabled" if self.editor and (self.editor.fitted or self.editor.saved_output)
                           and SET_PHASE_DISPLAY in self.actions else "disabled"])

    def set_view(self, editor, actions):
        self.actions = actions
        if self.editor != editor:
            self.editor = editor
            self._render()
        self._enable()
