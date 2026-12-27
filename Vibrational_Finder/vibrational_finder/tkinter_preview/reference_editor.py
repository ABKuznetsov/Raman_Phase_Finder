"""Tk renderer of the shared multi-profile reference editor."""

import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from vibrational_finder.interface_model.language import tr
from vibrational_finder.interface_model.reference_authoring import (
    COLLECTION_ACTIONS, FORMS, TABS, selected_source_ids, spectrum_file_pattern,
)
from vibrational_finder.interface_model.reference_guide import (
    INSTRUCTIONS, METHODS, PAGES, PROMPT, ReferenceGuide, guide_error, read_reply, save_template,
)


def _textbox(parent, height, *, cell=False):
    frame = parent if cell else ttk.Frame(parent)
    if not cell:
        frame.pack(fill="both", expand=True)
    style = ttk.Style(parent)
    text = tk.Text(frame, height=height, wrap="word", font="TkDefaultFont", undo=True, padx=8, pady=8,
                   background=style.lookup("TEntry", "fieldbackground") or "white",
                   foreground=style.lookup("TEntry", "foreground") or "black",
                   insertbackground=style.lookup("TEntry", "foreground") or "black")
    if cell:
        text.configure(width=35)
        return text
    scrollbar = ttk.Scrollbar(frame, command=text.yview)
    scrollbar.pack(side="right", fill="y")
    text.configure(yscrollcommand=scrollbar.set)
    text.pack(fill="both", expand=True)
    return text


def _fields(parent, draft, fields, values):
    readers = {}
    view = ttk.Frame(parent)
    view.pack(fill="both", expand=True)
    canvas = tk.Canvas(view, width=535, height=380, borderwidth=0, highlightthickness=0,
                       background=ttk.Style(parent).lookup("TFrame", "background") or "white")
    scroll = ttk.Scrollbar(view, orient="vertical", command=canvas.yview)
    canvas.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    canvas.pack(side="left", fill="both", expand=True)
    form = ttk.Frame(canvas, padding=6)
    window = canvas.create_window(0, 0, window=form, anchor="nw")
    canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window, width=event.width))
    form.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox("all")))
    def wheel(event):
        if form.winfo_height() > canvas.winfo_height():
            canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
            return "break"

    canvas.bind("<MouseWheel>", wheel)
    form.bind("<MouseWheel>", wheel)
    form.columnconfigure(1, weight=1)
    first = None
    for row, field in enumerate(fields):
        value = values[field.key]
        options = draft.options(field)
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
                ttk.Checkbutton(control, text=label[:75], variable=check).pack(anchor="w")
            if not checks:
                ttk.Label(control, text=tr("Add a source first.")).pack(anchor="w")
            reader = lambda checks=checks, value=value: selected_source_ids(
                value, tuple(key for key, check in checks.items() if check.get()),
            )
        elif field.kind == "multiline":
            control = _textbox(form, 3, cell=True)
            control.insert("1.0", value)
            reader = lambda widget=control: widget.get("1.0", "end-1c")
        else:
            control = ttk.Entry(form)
            if field.key in {"name", "formula", "alternative_name", "mode", "symmetry", "assignment", "x_unit", "y_unit"}:
                from .label_input import enable_indices
                enable_indices(control)
            control.insert(0, value)
            reader = control.get
        label = ttk.Label(form, text=tr(field.label))
        label.grid(row=row, sticky="nw", padx=(0, 8), pady=3)
        label.bind("<MouseWheel>", wheel)
        if field.kind != "multiline":
            control.bind("<MouseWheel>", wheel)
        control.grid(row=row, column=1, sticky="ew", pady=3)
        readers[field.key] = reader
        if first is None:
            first = control
    return view, readers, first


class _FieldsDialog(simpledialog.Dialog):
    def __init__(self, parent, draft, section, index, title):
        self.draft = draft
        self.section = section
        self.index = index
        self._read = {}
        super().__init__(parent, title=title)

    def body(self, parent):
        _, self._read, first = _fields(parent, self.draft, FORMS[self.section], self.draft.values(self.section, self.index))
        self.error = ttk.Label(parent, wraplength=510, justify="left")
        self.error.pack(fill="x")
        return first

    def validate(self):
        try:
            self.draft.set_fields(self.section, self.index, {key: read() for key, read in self._read.items()})
        except ValueError as exc:
            self.error.configure(text=guide_error(exc, tr))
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
        self.guide = None if draft.target else ReferenceGuide(draft)
        self.geometry("880x610" if self.guide else "820x510")
        self.minsize(620, 390)
        self.transient(parent)
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.bind("<Escape>", lambda _: self._close())
        layout = ttk.Frame(self, padding=10)
        layout.pack(fill="both", expand=True)
        if self.guide:
            self._build_guide(layout)
        else:
            tabs = ttk.Notebook(layout)
            tabs.pack(fill="both", expand=True)
            card = ttk.Frame(tabs, padding=8)
            tabs.add(card, text=tr("Reference"))
            self.summary = ttk.Label(card, wraplength=620, justify="left")
            self.summary.pack(anchor="w", fill="x", pady=(0, 10))
            ttk.Button(card, text=tr("Edit details…"), command=lambda: self._form("card", None, "Edit details…")).pack(anchor="w")
        for section, title, headers in TABS:
            if self.guide:
                page = self.pages["conditions" if section == "sources" else section]
            else:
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
            compact = self.guide and section == "sources"
            area.pack(fill="both", expand=not compact)
            columns = tuple(str(i) for i in range(len(headers)))
            table = ttk.Treeview(area, columns=columns, show="headings", selectmode="browse", height=3 if compact else 10)
            horizontal = ttk.Scrollbar(area, command=table.xview, orient="horizontal")
            horizontal.pack(side="bottom", fill="x")
            table.configure(xscrollcommand=horizontal.set)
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
        if self.guide:
            self._show_step()
        else:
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


    def _build_guide(self, layout):
        self.progress = ttk.Label(layout)
        self.progress.pack(fill="x")
        self.heading = ttk.Label(layout, font=("Segoe UI", 15, "bold"))
        self.heading.pack(fill="x", pady=(3, 5))
        self.hint = ttk.Label(layout, wraplength=760, justify="left")
        self.hint.pack(fill="x", pady=(0, 12))
        self.stack = ttk.Frame(layout)
        self.stack.pack(fill="both", expand=True)
        self.pages = {key: ttk.Frame(self.stack) for key in PAGES}
        self._read = {}
        self.form = None
        parent = self.pages["choice"]
        parent.rowconfigure(0, weight=1)
        for index, (method, title, help_text, action) in enumerate(METHODS):
            parent.columnconfigure(index, weight=1, uniform="cards")
            card = ttk.Frame(parent, padding=18, borderwidth=1, relief="solid")
            card.grid(column=index, row=0, sticky="nsew", padx=(0, 6) if not index else (6, 0))
            card.columnconfigure(0, weight=1)
            card.rowconfigure(0, weight=1)
            card.rowconfigure(3, weight=1)
            title_label = ttk.Label(card, text=tr(title), font=("Segoe UI", 13, "bold"))
            title_label.grid(row=1, sticky="ew")
            help_label = ttk.Label(card, text=tr(help_text), wraplength=310, justify="left")
            help_label.grid(row=2, sticky="ew", pady=10)
            card.bind("<Configure>", lambda e, h=help_label, t=title_label: (
                h.configure(wraplength=max(e.width-45, 140)), t.configure(wraplength=max(e.width-45, 140))))
            choose = ttk.Button(card, text=tr(action), command=lambda key=method: self._choose(key))
            choose.state(["selected"])
            choose.grid(row=4, sticky="ew")

        parent = self.pages["instructions"]
        for number, line in enumerate(INSTRUCTIONS, 1):
            ttk.Label(parent, text=f"{number}.   {tr(line)}", wraplength=730, justify="left").pack(fill="x", pady=7)
            if number == 1:
                row = ttk.Frame(parent)
                row.pack(fill="x")
                for ext in ("json", "txt"):
                    ttk.Button(row, text=tr("Save template") + " · " + ext.upper(),
                               command=lambda suffix=ext: self._template(suffix)).pack(side="left", padx=(0, 7))
            if number == 2:
                prompt = _textbox(parent, height=6)
                prompt.insert("1.0", tr(PROMPT))
                prompt.configure(state="disabled")
                ttk.Button(parent, text=tr("Copy request"), command=self._copy_prompt).pack(anchor="w", pady=4)

        parent = self.pages["answer"]
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=6)
        ttk.Button(row, text=tr("Open JSON or TXT…"), command=self._open_reply).pack(side="left")
        ttk.Button(row, text=tr("Paste from clipboard"), command=self._paste).pack(side="left", padx=6)
        self.reply = _textbox(parent, height=10)
        parent = self.pages["review"]
        self.summary = ttk.Label(parent, wraplength=740, justify="left")
        self.summary.pack(fill="x", pady=5)
        self.profiles = ttk.Combobox(parent, state="readonly")
        self.profiles.pack(fill="x", pady=(0, 8))
        self.profiles.bind("<<ComboboxSelected>>", self._show_plot)
        self.plot = tk.Canvas(parent, background="white", highlightthickness=0, height=160)
        self.plot.pack(fill="both", expand=True)
        self.plot.bind("<Configure>", self._draw_plot)
        self._graph = None
        footer = ttk.Frame(layout)
        footer.pack(fill="x", pady=(10, 0))
        self.cancel_button = ttk.Button(footer, text=tr("Cancel"), command=self._close)
        self.cancel_button.pack(side="left")
        self.save_button = ttk.Button(footer, command=self._next)
        self.save_button.state(["selected"])
        self.back_button = ttk.Button(footer, text=tr("Back"), command=self._back)
        self.error = ttk.Label(footer, wraplength=380, justify="left")
        self.error.pack(side="left", padx=8)

    def _show_plot(self, event=None):
        self._graph = self.guide.preview.plot(self.profiles.current(), tr)
        self._draw_plot()

    def _draw_plot(self, event=None):
        if not self._graph:
            return
        self.plot.delete("all")
        paths, labels = self._graph.drawing(self.plot.winfo_width(), self.plot.winfo_height())
        for color, points in paths:
            self.plot.create_line(points, fill=color, width=1.5)
        for x, y, text in labels:
            self.plot.create_text(x, y, text=text, fill="#263340")

    def _copy_prompt(self):
        self.clipboard_clear()
        self.clipboard_append(tr(PROMPT))

    def _template(self, suffix):
        path = filedialog.asksaveasfilename(parent=self, title=tr("Save template"), initialfile="raman-template." + suffix,
                                            defaultextension="." + suffix, filetypes=[(suffix.upper(), "*." + suffix)])
        if path:
            try:
                save_template(path)
                self.error.configure(text=tr("Template saved."))
            except (OSError, ValueError) as exc:
                self.error.configure(text=tr(str(exc)))

    def _set_reply(self, text):
        self.reply.delete("1.0", "end")
        self.reply.insert("1.0", text)
        self.reply.focus_set()
        self.error.configure(text="")

    def _paste(self):
        try:
            self._set_reply(self.clipboard_get())
        except tk.TclError:
            self.error.configure(text=tr("Open a file or paste the AI reply."))

    def _open_reply(self):
        path = filedialog.askopenfilename(parent=self, title=tr("Open JSON or TXT…"),
                                          filetypes=[("JSON / TXT", "*.json *.txt")])
        if path:
            try:
                self._set_reply(read_reply(path))
            except (OSError, ValueError) as exc:
                self.error.configure(text=tr(str(exc)))

    def _choose(self, method):
        self.guide.choose(method)
        self._show_step()

    def _back(self):
        if not self._saving:
            self.guide.back({k: get() for k, get in self._read.items()})
            self._show_step()

    def _next(self):
        if self._saving:
            return
        guide = self.guide
        if guide.page == "review":
            self._commit()
            return
        reply = self.reply.get("1.0", "end-1c") if guide.page == "answer" else ""
        if guide.page == "answer" and guide.replaces_reply(reply):
            if not messagebox.askyesno(self.title(), tr("Replace your reviewed AI draft with this reply?"),
                                       parent=self, default="no"):
                return
        try:
            guide.advance({k: get() for k, get in self._read.items()}, reply=reply)
        except ValueError as exc:
            self.error.configure(text=guide_error(exc, tr))
            return
        self._show_step()

    def _show_step(self):
        guide = self.guide
        key = guide.page
        self.error.configure(text="")
        self.draft = guide.draft
        progress, heading, hint = guide.heading(tr)
        self.progress.configure(text=progress)
        self.heading.configure(text=heading)
        self.hint.configure(text=hint)
        self.save_button.configure(text=tr(guide.next_label))
        self.save_button.pack_forget()
        self.back_button.pack_forget()
        if key != "choice":
            self.save_button.pack(side="right")
            self.back_button.pack(side="right", padx=6)
        for child in self.stack.pack_slaves():
            child.pack_forget()
        self._read = {}
        if self.form:
            self.form.destroy()
            self.form = None
        if guide.fields:
            self.form, self._read, first = _fields(self.pages[key], self.draft, guide.fields, guide.values)
            first.focus_set()
        if key == "review":
            self.summary.configure(text=guide.preview.summary(tr))
            self.profiles.configure(values=guide.preview.choices(tr))
            self.profiles.current(0)
            self._show_plot()
        if self.draft:
            self._refresh()
        self.pages[key].pack(fill="both", expand=True)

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
        if not self.guide:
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
            if self.guide and section == "sources" and index is None:
                self.guide.add_source_link()
            self._updated(section)
        self.grab_set()

    def _updated(self, section):
        if self.guide and section == "sources":
            self._show_step()
        else:
            self._refresh()

    def _act(self, section, action):
        if self.guide and section == "sources":
            self.guide.remember({k: get() for k, get in self._read.items()})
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
            self._updated(section)
        except (OSError, ValueError, ImportError) as exc:
            messagebox.showwarning(tr("Invalid reference"), tr(str(exc)), parent=self)

    def _close(self):
        if not self._saving:
            self.destroy()

    def _commit(self):
        try:
            payload = self.guide.result() if self.guide else self.draft.payload()
        except ValueError as exc:
            self.error.configure(text=tr(str(exc)))
            return
        self._saving = True
        if self.guide:
            self.back_button.state(["disabled"])
        self.error.configure(text="")
        self.save_button.state(["disabled"])
        self.cancel_button.state(["disabled"])
        self._save(payload, self.draft.target, self._complete)

    def _complete(self, error):
        if error:
            self._saving = False
            if self.guide:
                self.back_button.state(["!disabled"])
            self.error.configure(text=tr(error))
            self.save_button.state(["!disabled"])
            self.cancel_button.state(["!disabled"])
        else:
            self.destroy()
