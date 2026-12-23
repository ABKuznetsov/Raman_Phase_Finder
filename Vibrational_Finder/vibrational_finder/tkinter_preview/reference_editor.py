"""Tk renderer of the shared multi-profile reference editor."""

import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from vibrational_finder.interface_model.language import tr
from vibrational_finder.interface_model.reference_authoring import (
    COLLECTION_ACTIONS, FORMS, TABS, selected_source_ids, spectrum_file_pattern,
)


class _FieldsDialog(simpledialog.Dialog):
    def __init__(self, parent, draft, section, index, title):
        self.draft = draft
        self.section = section
        self.index = index
        self._read = {}
        super().__init__(parent, title=title)

    def body(self, parent):
        view = ttk.Frame(parent)
        view.pack(fill="both", expand=True)
        canvas = tk.Canvas(view, width=535, height=380, borderwidth=0, highlightthickness=0)
        scroll = ttk.Scrollbar(view, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        form = ttk.Frame(canvas, padding=6)
        window = canvas.create_window(0, 0, window=form, anchor="nw")
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window, width=event.width))
        form.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox("all")))
        form.columnconfigure(1, weight=1)
        values = self.draft.values(self.section, self.index)
        first = None
        for row, field in enumerate(FORMS[self.section]):
            value = values[field.key]
            options = self.draft.options(field)
            if field.kind in ("choice", "profile"):
                if value not in dict(options):
                    options = (*options, (value, value))
                keys = tuple(key for key, _ in options)
                control = ttk.Combobox(form, state="readonly", values=tuple(tr(label) for _, label in options))
                control.current(keys.index(value))
                reader = lambda widget=control, keys=keys: keys[widget.current()]
            elif field.kind == "sources":
                control = ttk.Frame(form)
                checks = {}
                for key, label in options:
                    check = checks[key] = tk.BooleanVar(control, value=key in value)
                    ttk.Checkbutton(control, text=label, variable=check).pack(anchor="w")
                if not checks:
                    ttk.Label(control, text=tr("Add sources on the Sources tab.")).pack(anchor="w")
                reader = lambda checks=checks, value=value: selected_source_ids(
                    value, tuple(key for key, check in checks.items() if check.get()),
                )
            elif field.kind == "multiline":
                control = tk.Text(form, height=3, width=35, wrap="word", font="TkDefaultFont")
                control.insert("1.0", value)
                reader = lambda widget=control: widget.get("1.0", "end-1c")
            else:
                control = ttk.Entry(form)
                control.insert(0, value)
                reader = control.get
            ttk.Label(form, text=tr(field.label)).grid(row=row, sticky="nw", padx=(0, 8), pady=3)
            control.grid(row=row, column=1, sticky="ew", pady=3)
            self._read[field.key] = reader
            if first is None:
                first = control
        self.error = ttk.Label(parent, wraplength=510, justify="left")
        self.error.pack(fill="x")
        return first

    def validate(self):
        try:
            self.draft.set_fields(self.section, self.index, {key: read() for key, read in self._read.items()})
        except ValueError as exc:
            self.error.configure(text=tr(str(exc)))
            return False
        self.result = True
        return True

    def destroy(self):
        self._read.clear()
        super().destroy()


class ReferenceCardEditor(tk.Toplevel):
    def __init__(self, parent, draft, save):
        super().__init__(parent)
        self.draft = draft
        self._save = save
        self._saving = False
        self.tables = {}
        self._controls = {}
        self.title(tr("Edit reference" if draft.target else "Create reference"))
        self.geometry("820x510")
        self.minsize(620, 390)
        self.transient(parent)
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.bind("<Escape>", lambda _: self._close())
        layout = ttk.Frame(self, padding=10)
        layout.pack(fill="both", expand=True)
        tabs = ttk.Notebook(layout)
        tabs.pack(fill="both", expand=True)
        card = ttk.Frame(tabs, padding=8)
        tabs.add(card, text=tr("Reference"))
        self.summary = ttk.Label(card, wraplength=620, justify="left")
        self.summary.pack(anchor="w", fill="x", pady=(0, 10))
        ttk.Button(card, text=tr("Edit details…"), command=lambda: self._form("card", None, "Edit details…")).pack(anchor="w")
        for section, title, headers in TABS:
            page = ttk.Frame(tabs, padding=8)
            tabs.add(page, text=tr(title))
            controls = ttk.Frame(page)
            controls.pack(fill="x", pady=(0, 5))
            self._controls[section] = {}
            for action, label in COLLECTION_ACTIONS[section]:
                button = ttk.Button(controls, text=tr(label), command=lambda s=section, a=action: self._act(s, a))
                self._controls[section][action] = button
                button.pack(side="left", padx=(0, 5))
            area = ttk.Frame(page)
            area.pack(fill="both", expand=True)
            columns = tuple(str(i) for i in range(len(headers)))
            table = ttk.Treeview(area, columns=columns, show="headings", selectmode="browse")
            scroll = ttk.Scrollbar(area, command=table.yview)
            scroll.pack(side="right", fill="y")
            table.configure(yscrollcommand=scroll.set)
            for key, header in zip(columns, headers):
                table.heading(key, text=tr(header))
                table.column(key, width=110, minwidth=55)
            table.pack(fill="both", expand=True)
            self.tables[section] = table
            table.bind("<<TreeviewSelect>>", lambda _, s=section: self._selection(s))
            table.bind("<Double-1>", lambda _, s=section: self._act(s, "edit"))
        footer = ttk.Frame(layout)
        footer.pack(fill="x", pady=(7, 0))
        self.error = ttk.Label(footer, wraplength=570, justify="left")
        self.error.pack(side="left", fill="x", expand=True)
        self.save_button = ttk.Button(footer, text=tr("Save"), command=self._commit)
        self.save_button.pack(side="right")
        self.cancel_button = ttk.Button(footer, text=tr("Cancel"), command=self._close)
        self.cancel_button.pack(side="right", padx=6)
        self._refresh()
        self.wait_visibility()
        self.grab_set()

    def _selected(self, section):
        selection = self.tables[section].selection()
        return int(selection[0]) if selection else None

    def _selection(self, section):
        state = ["!disabled"] if self._selected(section) is not None else ["disabled"]
        for action in ("edit", "replace", "remove"):
            button = self._controls[section].get(action)
            if button is not None:
                button.state(state)

    def _refresh(self):
        values = self.draft.values("card")
        summary = (values["name"], values["formula"], values["notes"], ", ".join(values["source_ids"]))
        self.summary.configure(text="\n\n".join(filter(None, summary)) or tr("Add the phase name or formula."))
        for section, table in self.tables.items():
            selected = self._selected(section)
            rows = self.draft.rows(section)
            table.delete(*table.get_children())
            for i, row in enumerate(rows):
                values = tuple(tr(str(value)) if value is not None and section == "sources" and j == 1 else
                               "" if value is None else value for j, value in enumerate(row))
                table.insert("", "end", iid=str(i), values=values)
            if rows and selected is not None:
                table.selection_set(str(min(selected, len(rows) - 1)))
            self._selection(section)

    def _form(self, section, index, title):
        if self._saving:
            return
        dialog = _FieldsDialog(self, self.draft, section, index, tr(title))
        if dialog.result:
            self._refresh()
        self.grab_set()

    def _act(self, section, action):
        if self._saving:
            return
        index = self._selected(section)
        if action in ("edit", "replace", "remove") and index is None:
            return
        if action in ("add", "edit"):
            self._form(section, index if action == "edit" else None, dict(COLLECTION_ACTIONS[section])[action])
            return
        try:
            if action == "remove":
                self.draft.remove(section, index)
            else:
                path = filedialog.askopenfilename(parent=self, title=tr("Attach Raman spectrum"),
                                                  filetypes=((tr("Spectra"), spectrum_file_pattern()),))
                if not path:
                    return
                self.draft.attach_spectrum(path, index if action == "replace" else None)
            self._refresh()
        except (OSError, ValueError, ImportError) as exc:
            messagebox.showwarning(tr("Invalid reference"), tr(str(exc)), parent=self)

    def _close(self):
        if not self._saving:
            self.destroy()

    def _commit(self):
        try:
            payload = self.draft.payload()
        except ValueError as exc:
            self.error.configure(text=tr(str(exc)))
            return
        self._saving = True
        self.error.configure(text="")
        self.save_button.state(["disabled"])
        self.cancel_button.state(["disabled"])
        self._save(payload, self.draft.target, self._complete)

    def _complete(self, error):
        if error:
            self._saving = False
            self.error.configure(text=tr(error))
            self.save_button.state(["!disabled"])
            self.cancel_button.state(["!disabled"])
        else:
            self.destroy()
