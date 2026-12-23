"""Render saved results and workflow inputs from the frontend contract."""

import tkinter as tk
from tkinter import filedialog, simpledialog, ttk

from vibrational_finder.interface_model.language import tr
from vibrational_finder.interface_model.method_editor import editor_parameters
from vibrational_finder.interface_model.scientific_results import (
    CAPTURE_OPERATIONS, RESULT_ACTIONS, RESULT_PAGE_SIZE, result_content, result_label, result_provenance,
)
from vibrational_finder.plugin_api.frontend import (
    CANCEL_ANALYSIS, CANCEL_WORKFLOW, LIST_ANALYSES, LIST_WORKFLOWS, OPEN_WORKFLOW, RUN_ANALYSIS, RUN_WORKFLOW,
    SUMMARIZE_SPECTRUM, AnalysisChoice,
)

from .language import caption
from .plot import SpectrumPlot


def _combo(parent, labels, width=26):
    combo = ttk.Combobox(parent, state="readonly", values=labels, width=width)
    if labels:
        combo.current(0)
    return combo


class CalculationInputs(simpledialog.Dialog):
    def __init__(self, parent, choices, artifacts, *, preferred=None):
        self.choices, self.artifacts = choices, artifacts
        self.preferred = preferred
        self.result = None
        self.parameters = {}
        title = "Run plugin method" if isinstance(choices[0], AnalysisChoice) else "Select workflow inputs"
        super().__init__(parent, tr(title))

    def body(self, frame):
        self.choice = _combo(frame, [item.label for item in self.choices], width=58)
        self.choice.pack(fill="x", pady=(0, 8))
        self.choice.bind("<<ComboboxSelected>>", self._render)
        self.inputs = ttk.Frame(frame)
        self.inputs.pack(fill="x")
        self.error = ttk.Label(frame, wraplength=440)
        self.error.pack(fill="x", pady=4)
        self._render()
        return self.choice

    def _render(self, _event=None):
        for child in self.inputs.winfo_children():
            child.destroy()
        choice = self.choices[self.choice.current()]
        self.bindings = []
        self.fields = {}
        self.methods = []
        self.error.configure(text="")
        self.inputs.columnconfigure(1, weight=1)
        for row, port in enumerate(choice.inputs):
            options = [item for item in self.artifacts if item.ref.kind == port.artifact_kind]
            labels = [f"{i + 1}. {result_label(item)}" for i, item in enumerate(options)]
            ttk.Label(self.inputs, text=f"{port.name} ({port.artifact_kind})").grid(row=row, sticky="w", padx=(0, 8))
            combo = _combo(self.inputs, labels)
            combo.grid(row=row, column=1, sticky="ew")
            if options:
                combo.current(next((i for i, item in enumerate(options) if item.ref == self.preferred), 0))
            else:
                combo.configure(state="disabled")
                combo.set(tr("No matching saved result"))
            self.bindings.append((combo, options))
        if isinstance(choice, AnalysisChoice):
            for row, field in enumerate(choice.parameters, len(choice.inputs)):
                ttk.Label(self.inputs, text=field.label).grid(row=row, sticky="w", padx=(0, 8))
                value = tk.StringVar(self.inputs, str(field.default))
                ttk.Spinbox(self.inputs, from_=field.minimum, to=field.maximum, increment=field.step,
                            textvariable=value).grid(row=row, column=1, sticky="ew")
                self.fields[field.id] = value
        else:
            for row, step in enumerate((s for s in choice.steps if s.alternatives), len(choice.inputs)):
                labels = [tr("Use recipe method"), *(f"{m.label} · {m.method.plugin_id} {m.method.version}"
                                                   for m in step.alternatives)]
                ttk.Label(self.inputs, text=f"{tr('Method')} · {step.id}").grid(row=row, sticky="w", padx=(0, 8))
                combo = _combo(self.inputs, labels)
                combo.grid(row=row, column=1, sticky="ew")
                self.methods.append((step, combo))

    def validate(self):
        if any(combo.current() < 0 for combo, _ in self.bindings):
            self.error.configure(text=tr("Choose a saved result of the declared type for every input."))
            return False
        choice = self.choices[self.choice.current()]
        if isinstance(choice, AnalysisChoice):
            try:
                self.parameters = editor_parameters(choice, {key: value.get() for key, value in self.fields.items()})
            except ValueError as exc:
                self.error.configure(text=str(exc))
                return False
        return True

    def apply(self):
        choice = self.choices[self.choice.current()]
        targets = tuple(options[combo.current()].ref for combo, options in self.bindings)
        if isinstance(choice, AnalysisChoice):
            self.result = (RUN_ANALYSIS, dict(targets=targets, parameters=self.parameters, analysis_method=choice.method))
        else:
            overrides = tuple((step.id, step.alternatives[combo.current() - 1].method)
                              for step, combo in self.methods if combo.current() > 0)
            self.result = (RUN_WORKFLOW, dict(targets=(choice.target, *targets), workflow_methods=overrides))


class ScientificResultsWindow(tk.Toplevel):
    def __init__(self, desktop, *, read_only=False):
        super().__init__(desktop.root)
        self.desktop = desktop
        self.title(tr("Scientific Results"))
        self.geometry("930x590")
        self.minsize(680, 460)
        self.transient(desktop.root)
        self.view = None
        self.pending = None
        self._artifacts = {}
        self._shown = self._selected_output = None
        self._content = None
        self._offset = 0
        self.buttons = {}
        groups = (tuple(CAPTURE_OPERATIONS), (SUMMARIZE_SPECTRUM, LIST_ANALYSES, CANCEL_ANALYSIS),
                  (LIST_WORKFLOWS, OPEN_WORKFLOW, CANCEL_WORKFLOW))
        for commands in groups if not read_only else ():
            bar = ttk.Frame(self)
            bar.pack(fill="x", padx=8, pady=3)
            for action in commands:
                button = ttk.Button(bar, command=lambda key=action: self._invoke(key))
                caption(button, RESULT_ACTIONS[action].label).pack(side="left", padx=(0, 4))
                self.buttons[action] = button
        self.status = ttk.Label(self, wraplength=680)
        self.status.pack(side="bottom", fill="x", padx=8, pady=5)
        split = ttk.Panedwindow(self, orient="horizontal")
        split.pack(fill="both", expand=True, padx=8, pady=4)
        self.items = ttk.Treeview(split, show="tree", selectmode="browse", height=12)
        self.items.column("#0", width=225, stretch=True)
        self.items.bind("<<TreeviewSelect>>", self._render)
        split.add(self.items, weight=1)
        detail = ttk.Frame(split)
        split.add(detail, weight=3)
        self.provenance = tk.Text(detail, height=6, wrap="word", state="disabled")
        self.provenance.pack(fill="x", pady=(0, 4))
        self.plot = SpectrumPlot(detail)
        self.scalar = ttk.Label(detail, anchor="center")
        self.table_pane = ttk.Frame(detail)
        self.table_pane.columnconfigure(0, weight=1)
        self.table_pane.rowconfigure(0, weight=1)
        self.table = ttk.Treeview(self.table_pane, show="headings", height=8)
        self.table.grid(row=0, column=0, sticky="nsew")
        for orient, row, col, axis in (("vertical", 0, 1, "y"), ("horizontal", 1, 0, "x")):
            scroll = ttk.Scrollbar(self.table_pane, orient=orient, command=getattr(self.table, axis + "view"))
            scroll.grid(row=row, column=col, sticky="ns" if axis == "y" else "ew")
            self.table.configure(**{axis + "scrollcommand": scroll.set})
        paging = ttk.Frame(self.table_pane)
        paging.grid(row=2, sticky="ew")
        self.previous = caption(ttk.Button(paging, command=lambda: self._page(-1)), "Previous page")
        self.next = caption(ttk.Button(paging, command=lambda: self._page(1)), "Next page")
        self.previous.pack(side="left")
        self.next.pack(side="right")
        self.range = ttk.Label(paging, anchor="center")
        self.range.pack(fill="x")
        self.observe(desktop.view)

    def select_ref(self, ref):
        row = next((str(i) for i, item in enumerate(self.view.scientific_results) if item.ref == ref), None)
        if row is not None and self.items.exists(row):
            self.items.selection_set(row)
            self.items.see(row)
            self._render()

    def _selected(self):
        selected = self.items.selection()
        if selected and "result" in self.items.item(selected[0], "tags"):
            return self.view.scientific_results[int(selected[0])]
        return None

    def _render(self, _event=None):
        artifact = self._selected()
        self._enable()
        if self._shown is artifact and artifact is not None:
            return
        self._shown = artifact
        self.provenance.configure(state="normal")
        self.provenance.delete("1.0", "end")
        if artifact is not None:
            self.provenance.insert("1.0", result_provenance(artifact, self._artifacts))
        self.provenance.configure(state="disabled")
        for widget in (self.plot, self.scalar, self.table_pane):
            widget.pack_forget()
        self._content = result_content(artifact.payload) if artifact else None
        content = self._content
        if content and content.spectrum is not None:
            self.plot.set_title(artifact.title)
            self.plot.set_spectrum(content.spectrum)
            self.plot.pack(fill="both", expand=True)
        elif content and content.columns:
            columns = tuple(f"c{i}" for i in range(len(content.columns)))
            self.table.configure(columns=columns)
            for column, title in zip(columns, content.columns, strict=True):
                self.table.heading(column, text=tr(title))
                self.table.column(column, width=max(105, min(230, len(title) * 7)), stretch=False)
            self._offset = 0
            self._page(0)
            self.table_pane.pack(fill="both", expand=True)
        else:
            self.scalar.configure(text=content.scalar if content else tr("No scientific results captured yet."))
            self.scalar.pack(fill="both", expand=True)

    def _page(self, direction):
        rows = self._content.rows
        self._offset += direction * RESULT_PAGE_SIZE
        end = min(self._offset + RESULT_PAGE_SIZE, len(rows))
        self.table.delete(*self.table.get_children())
        for row in rows[self._offset:end]:
            self.table.insert("", "end", values=["—" if value is None else value for value in row])
        self.range.configure(text=f"{self._offset + 1 if rows else 0}–{end} / {len(rows)}")
        self.previous.state(["!disabled" if self._offset else "disabled"])
        self.next.state(["!disabled" if end < len(rows) else "disabled"])

    def _enable(self):
        actions = {item.id for item in self.view.actions}
        artifact = self._selected()
        for action, button in self.buttons.items():
            enabled = action in actions
            if action == SUMMARIZE_SPECTRUM:
                enabled = enabled and artifact is not None and artifact.ref.kind == "spectrum"
            elif action == LIST_ANALYSES:
                enabled = enabled and artifact is not None
            button.state(["!disabled" if enabled else "disabled"])

    def _invoke(self, action):
        args = {}
        selected = self._selected()
        if action in (SUMMARIZE_SPECTRUM, LIST_ANALYSES):
            args["targets"] = (selected.ref,)
        elif action == OPEN_WORKFLOW:
            path = filedialog.askopenfilename(parent=self, title=tr("Open workflow recipe…"),
                                              filetypes=[(tr("Raman workflow recipes"), "*.json *.JSON")])
            if not path:
                return
            args["paths"] = (path,)
        elif action in (CANCEL_WORKFLOW, CANCEL_ANALYSIS):
            args["targets"] = (self.view.jobs[-1].target,)
        accepted = self.desktop._submit(action, **args)
        message = self.desktop.status.get()
        if accepted:
            if action in (OPEN_WORKFLOW, LIST_WORKFLOWS, LIST_ANALYSES):
                self.pending = (self.desktop._last_job, action, selected.ref if selected else None)
            self.desktop.refresh()
            if self.desktop._last_job is not None:
                message = self.desktop.status.get()
        self.status.configure(text=message)

    def observe(self, view):
        previous = self.view
        artifacts_changed = previous is None or previous.scientific_results is not view.scientific_results
        selected = self._selected() if previous is not None else None
        self.view = view
        if artifacts_changed:
            self._artifacts = {item.ref: item for item in view.scientific_results}
            self.items.delete(*self.items.get_children())
            for i, item in enumerate(view.scientific_results):
                self.items.insert("", "end", iid=str(i), text=result_label(item), tags=("result",))
        target = (view.result_selection if self._selected_output != view.result_selection or artifacts_changed and not selected
                  else selected.ref if selected else None)
        self._selected_output = view.result_selection
        if artifacts_changed or target is not None and (selected is None or selected.ref != target):
            row = next((str(i) for i, item in enumerate(view.scientific_results) if item.ref == target), "0")
            if self.items.exists(row):
                self.items.selection_set(row)
                self.items.see(row)
        self._render()
        if view.jobs:
            self.status.configure(text=self.desktop.status.get())
            job = view.jobs[-1]
            if self.pending and self.pending[0] == job.target and job.status not in ("queued", "running"):
                _, action, preferred = self.pending
                self.pending = None
                if job.status == "finished":
                    self.desktop.root.after_idle(lambda: self._choose_inputs(action, job.target, preferred))

    def _choose_inputs(self, action, job, preferred):
        view = self.view
        if not self.winfo_exists() or not view.jobs or view.jobs[-1].target != job:
            return
        if action == OPEN_WORKFLOW:
            choices = (view.workflow_recipe,) if view.workflow_recipe else ()
        elif action == LIST_ANALYSES:
            choices = view.analyses
        else:
            choices = view.workflows
        if not choices:
            return
        dialog = CalculationInputs(self, choices, view.scientific_results, preferred=preferred)
        if dialog.result and self.winfo_exists():
            command, args = dialog.result
            self.desktop._submit_panel(command, **args)
            self.status.configure(text=self.desktop.status.get())
