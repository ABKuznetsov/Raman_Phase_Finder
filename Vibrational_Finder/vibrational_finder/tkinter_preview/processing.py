"""Tk renderer for host-defined processing panels and band rows."""

import tkinter as tk
from tkinter import simpledialog, ttk

from vibrational_finder.apps.frontend_processing import ACTIONS, BAND_ACTIONS, BAND_TABLE
from vibrational_finder.interface_model.bands import BAND_COLUMNS
from vibrational_finder.interface_model.commands import Command
from vibrational_finder.interface_model.language import tr
from vibrational_finder.interface_model.method_editor import editor_parameters, method_choices
from vibrational_finder.interface_model.phases import PHASE_ACTIONS
from vibrational_finder.interface_model.processing import control_parameters, preview_parameters
from vibrational_finder.plugin_api.frontend import REFRESH_METHODS, SELECT_BAND

from .language import caption, choices, heading, watch
from .phase_editor import PhaseControls


def _enabled(widget, enabled):
    widget.state(["!disabled" if enabled else "disabled"])


def _release_fields(fields):
    # A variable trace points back at the pane. Detach it on the Tcl thread.
    for var, _ in fields.values():
        for modes, callback in var.trace_info():
            var.trace_remove(modes, callback)
    fields.clear()


class ProcessingPane(ttk.Frame):
    def __init__(self, parent, spec, submit, export, setup):
        super().__init__(parent)
        self.spec, self.submit = spec, submit
        self.view = None
        self.actions = set()
        self.panels = spec.processing_sections
        self.fields = {}
        self.buttons = {}
        self.provider = None
        self.external_fields = {}
        self._forms = {}
        history = ttk.Frame(self)
        history.pack(fill="x")
        for item in spec.processing_history_buttons:
            button = ttk.Button(history, command=lambda key=item.command: submit(key))
            caption(button, item.label_key).pack(side="left", expand=True, fill="x", padx=1)
            self.buttons[item.command] = button

        self.selector = ttk.Combobox(self, state="readonly", width=18)
        self.selector.pack(fill="x", pady=5)
        choices(self.selector, tuple(p.title_key for p in self.panels))
        self.selector.current(next((i for i, p in enumerate(self.panels) if p.initially_expanded), 0))
        self.selector.bind("<<ComboboxSelected>>", self._select)
        self.hint = ttk.Label(self, wraplength=292, justify="left")
        self.hint.pack(fill="x")
        self.methods = ttk.Frame(self)
        self.provider_combo = ttk.Combobox(self.methods, state="readonly", width=14)
        self.provider_combo.bind("<<ComboboxSelected>>", self._choose_method)
        self.refresh_methods = caption(ttk.Button(self.methods, command=lambda: submit(REFRESH_METHODS)),
                                       PHASE_ACTIONS[REFRESH_METHODS].label)
        self.refresh_methods.pack(side="right")
        self.external = ttk.Frame(self)
        self.external.columnconfigure(1, weight=1)
        self.body = ttk.Frame(self)
        self.body.columnconfigure(1, weight=1)
        self.controls = ttk.Frame(self)
        self.controls.pack(fill="x")
        self.controls.columnconfigure(0, weight=1)
        self.controls.columnconfigure(1, weight=1)
        self.run = ttk.Button(self.controls, command=self._run)
        self.run.grid(row=0, columnspan=2, sticky="ew")
        self.apply = ttk.Button(self.controls, command=lambda: self._finish(Command.APPLY_PROCESSING))
        self.cancel = caption(ttk.Button(self.controls, command=lambda: self._finish(Command.CANCEL_PROCESSING)), "Cancel")
        self.notice = ttk.Label(self, justify="left", wraplength=292)
        self.notice.pack(fill="x", pady=3)
        caption(ttk.Button(self, command=setup), "Settings…").pack(side="bottom", fill="x", pady=2)

        self.options = PhaseControls(self, submit, export)
        self.bands = BandTable(self, submit)
        self.section = None
        self._select()
        watch(self, "availability", lambda pane: pane._update(), initial=False)

    def destroy(self):
        _release_fields(self.fields)
        _release_fields(self.external_fields)
        super().destroy()

    def open_section(self, key):
        index = next((i for i, section in enumerate(self.panels) if section.key == key), None)
        if index is not None and self.selector.current() != index:
            self.selector.current(index)
            self._select(event=True)

    def _select(self, event=None):
        if event and self.view and self.view.processing_preview:
            self._finish(Command.CANCEL_PROCESSING)
        section = self.panels[self.selector.current()]
        if self.section == section:
            return
        if self.section:
            self._forms[self.section.key] = {key: var.get() for key, (var, _) in self.fields.items()}
        self.section = section
        from vibrational_finder.apps import processing_defaults
        section = processing_defaults.editor(section)
        for widget in self.body.winfo_children():
            widget.destroy()
        _release_fields(self.fields)
        caption(self.hint, section.hint)
        caption(self.run, section.action_label)
        caption(self.apply, section.apply_label)
        saved = self._forms.get(section.key, {})
        for i, f in enumerate(section.fields):
            initial = saved.get(f.id, f.default)
            if isinstance(f.default, bool):
                var = tk.BooleanVar(self, initial)
                widget = caption(ttk.Checkbutton(self.body, variable=var), f.label)
                widget.grid(row=i, columnspan=2, sticky="w")
            else:
                caption(ttk.Label(self.body, wraplength=140), f.label).grid(row=i, sticky="w", padx=(0, 5))
                var = tk.StringVar(self, initial)
                if f.choices:
                    widget = ttk.Combobox(self.body, state="readonly", width=12)
                    choices(widget, tuple(label for _, label in f.choices))
                    values = tuple(value for value, _ in f.choices)
                    widget.current(next(j for j, v in enumerate(values) if str(v) == str(initial)))
                    widget.bind("<<ComboboxSelected>>", lambda e, opts=values, v=var: v.set(opts[e.widget.current()]))
                else:
                    widget = ttk.Spinbox(self.body, from_=f.minimum, to=f.maximum, increment=f.step,
                                         textvariable=var, width=12)
                widget.grid(row=i, column=1, sticky="ew", pady=2)
            self.fields[f.id] = var, widget
            var.trace_add("write", self._parameters_changed)
        self.unit = ttk.Label(self.body)
        if section.axis_unit:
            caption(ttk.Label(self.body), "Axis unit").grid(row=len(section.fields), column=0, sticky="w")
            self.unit.grid(row=len(section.fields), column=1, sticky="w")
        self.methods.pack_forget()
        self.provider_combo.pack_forget()
        if section.method_slot or section.phase_layers:
            self.methods.pack(before=self.controls, fill="x", pady=2)
        if section.methods:
            self.provider_combo.pack(side="left", fill="x", expand=True)
            choices(self.provider_combo, ("Built-in", *(name for name, _ in method_choices(section.methods))))
            method = processing_defaults.provider(section.key, section.methods)
            self.provider_combo.current(section.methods.index(method) + 1 if method else 0)
        else:
            self.provider_combo.set("")
        self._choose_method()
        for panel, show in ((self.options, section.phase_layers), (self.bands, section.band_table)):
            panel.pack_forget()
            if show:
                panel.pack(fill="both", expand=True)
        self._update()
        if (event and section.phase_layers and REFRESH_METHODS in self.actions
                and self.view.phase_editor and not self.view.phase_editor.models_loaded):
            self.submit(REFRESH_METHODS)

    def _choose_method(self, event=None):
        if event and self.view and self.view.processing_preview:
            self._finish(Command.CANCEL_PROCESSING)
        index = self.provider_combo.current()
        self.provider = self.section.methods[index - 1] if index > 0 else None
        self.body.pack_forget()
        self.external.pack_forget()
        for widget in self.external.winfo_children():
            widget.destroy()
        _release_fields(self.external_fields)
        if self.provider is None:
            if self.section.fields:
                self.body.pack(before=self.controls, fill="x", pady=4)
        elif self.provider.parameters:
            self.external.pack(before=self.controls, fill="x", pady=4)
            for i, f in enumerate(self.provider.parameters):
                ttk.Label(self.external, text=f.label, wraplength=140).grid(row=i, sticky="w", padx=(0, 5))
                var = tk.StringVar(self, str(f.default))
                widget = ttk.Spinbox(self.external, from_=f.minimum, to=f.maximum, increment=f.step,
                                     textvariable=var, width=12)
                widget.grid(row=i, column=1, sticky="ew", pady=2)
                self.external_fields[f.id] = var, widget
                var.trace_add("write", self._parameters_changed)
        self._update()

    def values(self):
        if self.provider is not None:
            return editor_parameters(self.provider, {k: v.get() for k, (v, _) in self.external_fields.items()})
        values = {}
        for f in self.section.fields:
            var, widget = self.fields[f.id]
            if not f.enabled(values.get("method")):
                continue
            if f.choices:
                value = f.choices[widget.current()][0]
            elif isinstance(f.default, bool):
                value = var.get()
            else:
                try:
                    value = (float if f.decimals else int)(var.get().replace(",", "."))
                except ValueError:
                    raise ValueError(f"{tr(f.label)} — {tr('Invalid value')}") from None
            values[f.id] = value
        return control_parameters(self.section, values)

    def _run(self):
        if self.provider is not None:
            self.submit(self.section.action, processing_method=self.provider.method, parameters=self.values())
            return
        params = {}
        if self.section.action == Command.PREVIEW_PROCESSING:
            params = {"section": self.section.key, **preview_parameters(self.section, self.values())}
        self.submit(self.section.action, parameters=params)

    def _finish(self, command):
        pending = self.view.processing_preview
        if pending:
            self.submit(command, targets=(pending.target,))

    def _parameters_changed(self, *_):
        pending = self.view.processing_preview if self.view else None
        if pending is not None and pending.band_detection is not None:
            self._finish(Command.CANCEL_PROCESSING)
        self._update()

    def _update(self, *_):
        section = self.section
        pending = self.view.processing_preview if self.view else None
        spectrum = self.view.context.spectrum if self.view else None
        busy = self.view and any(j.status in ("queued", "running") for j in self.view.jobs)
        available = section.action in self.actions and section.preview_available
        self.unit.configure(text=(spectrum.x_unit or "—") if spectrum else "")
        _enabled(self.selector, not busy)
        _enabled(self.refresh_methods, REFRESH_METHODS in self.actions)
        _enabled(self.provider_combo, not busy and available)
        for _, widget in self.external_fields.values():
            _enabled(widget, not busy and available)
        for cmd, button in self.buttons.items():
            _enabled(button, cmd in self.actions)
        method = self.fields["method"][0].get() if "method" in self.fields else None
        for f in section.fields:
            _enabled(self.fields[f.id][1], not busy and f.enabled(method) and available)
        valid = True
        message = ""
        try:
            values = self.values()
            if self.provider is None and section.action == Command.PREVIEW_PROCESSING:
                values = preview_parameters(section, values)
        except ValueError as exc:
            valid, values, message = False, None, str(exc)
        _enabled(self.run, valid and available)
        if pending:
            ref = self.provider.method if self.provider is not None else None
            matches = pending.section == section.key and pending.parameters == values and pending.method == ref
            self.apply.grid(row=1, column=0, sticky="ew", pady=(3, 0), padx=(0, 2))
            self.cancel.grid(row=1, column=1, sticky="ew", pady=(3, 0))
            _enabled(self.apply, matches and Command.APPLY_PROCESSING in self.actions)
            _enabled(self.cancel, Command.CANCEL_PROCESSING in self.actions)
            if valid:
                message = tr(pending.message or "Preview ready") if matches else tr("Preview again before applying.")
        else:
            if section.requires_preview:
                self.apply.grid(row=1, column=0, sticky="ew", pady=(3, 0), padx=(0, 2))
                self.cancel.grid(row=1, column=1, sticky="ew", pady=(3, 0))
                _enabled(self.apply, False)
                _enabled(self.cancel, False)
            else:
                self.apply.grid_remove()
                self.cancel.grid_remove()
            jobs = self.view.jobs if self.view else ()
            if valid and section.band_table and jobs and jobs[-1].status == "finished" and jobs[-1].label == "Apply detected":
                message = jobs[-1].message
        if not spectrum:
            message = tr(self.spec.processing_unavailable_hint)
        elif section.phase_layers and self.view.phase_editor and self.view.phase_editor.saved_output:
            message = tr("Saved residual. Select the original measurement to recalculate.")
        elif not busy and not section.preview_available:
            message = tr("Enable SciPy in Settings to process spectra.")
        elif not busy and section.phase_layers and section.action not in self.actions:
            message = tr("Accept a phase before deconvolution.")
        self.notice.configure(text=message)

    def set_view(self, view):
        self.actions = {a.id for a in view.actions}
        panels = view.processing_panels or self.spec.processing_sections
        if self.panels != panels:
            current = self.section.key if self.section else None
            self.selector.set("")
            choices(self.selector, tuple(p.title_key for p in panels))
            self.selector.current(next((i for i, p in enumerate(panels) if p.key == current), 0))
        if not self.view or self.view.active_spectrum != view.active_spectrum or self.panels != panels:
            self._forms.clear()
            self.section = None
        self.panels = panels
        self.view = view
        self._select()
        self.options.set_view(view.phase_editor, self.actions)
        self.bands.set_view(view, self.actions)
        self._update()


class BandTable(ttk.Frame):
    def __init__(self, parent, submit):
        super().__init__(parent)
        self.submit = submit
        self.actions = set()
        self.rows = ()
        self.selected = None
        self.buttons = {}
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        bar = ttk.Frame(self)
        bar.grid(row=0, sticky="ew")
        for action, label in zip(BAND_ACTIONS, ("Add", "Modify", "Delete"), strict=True):
            button = ttk.Button(bar, command=lambda a=action: self._invoke(a))
            self.buttons[action] = caption(button, label)
            button.pack(side="left", expand=True, fill="x")
        self.tree = tree = ttk.Treeview(self, columns=[key for _, key, _ in BAND_COLUMNS],
                                         height=4, show="headings", selectmode="browse")
        for title, key, numeric in BAND_COLUMNS:
            heading(tree, key, title)
            tree.column(key, width=95 if numeric else 130, stretch=False)
        tree.grid(row=1, sticky="nsew")
        for orientation, row, col, axis in (("horizontal", 2, 0, "x"), ("vertical", 1, 1, "y")):
            scroll = ttk.Scrollbar(self, orient=orientation, command=getattr(tree, axis + "view"))
            tree.configure(**{axis + "scrollcommand": scroll.set})
            scroll.grid(row=row, column=col, sticky="ew" if row == 2 else "ns")
        tree.bind("<<TreeviewSelect>>", self._selection_changed)
        tree.bind("<Double-1>", self._double_click)

    def _double_click(self, event):
        col = self.tree.identify_column(event.x)
        if col and self.tree.identify_region(event.x, event.y) == "cell":
            self._invoke(Command.EDIT_BAND, int(col[1:]) - 1)

    def _invoke(self, action, column=0):
        if action not in self.actions:
            return
        if action == Command.ADD_BAND:
            self.submit(action)
            return
        selected = self.tree.selection()
        if not selected:
            return
        row = int(selected[0])
        if action == Command.DELETE_BAND:
            self.submit(action, parameters={"row": row})
            return
        title, key, _ = BAND_COLUMNS[column]
        rows = self.rows
        text = simpledialog.askstring(tr(ACTIONS[action].label), tr(title),
                                      initialvalue=str(rows[row].cells[column]), parent=self)
        if text is not None and self.rows is rows:
            self.submit(action, parameters={"row": row, "field": key, "text": text})

    def _update(self, *_):
        for cmd, button in self.buttons.items():
            _enabled(button, cmd in self.actions and (cmd == Command.ADD_BAND or self.tree.selection()))

    def _selection_changed(self, _event):
        selection = self.tree.selection()
        if selection and SELECT_BAND in self.actions:
            target = self.rows[int(selection[0])].target
            if target is not None and target != self.selected:
                self.submit(SELECT_BAND, targets=(target,))
        self._update()

    def set_view(self, view, actions):
        self.actions = actions
        self.selected = view.selected_band
        rows = next((t.rows for t in view.tables if t.id == BAND_TABLE), ())
        if self.rows != rows:
            self.rows = rows
            self.tree.delete(*self.tree.get_children())
            for i, row in enumerate(rows):
                self.tree.insert("", "end", iid=str(i), values=tuple(
                    f"{v:.6g}" if isinstance(v, float) else v for v in row.cells))
        selected_row = next((str(i) for i, row in enumerate(rows)
                             if self.selected is not None and row.target == self.selected), None)
        if selected_row is not None:
            if self.tree.selection() != (selected_row,):
                self.tree.selection_set(selected_row)
                self.tree.see(selected_row)
        elif self.tree.selection():
            self.tree.selection_remove(*self.tree.selection())
        self._update()
