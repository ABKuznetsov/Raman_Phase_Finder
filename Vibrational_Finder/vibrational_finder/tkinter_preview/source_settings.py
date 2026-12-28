"""Tk renderer for source settings and the shared REST mapping form."""

from dataclasses import asdict
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from urllib.parse import urlsplit
import webbrowser

from vibrational_finder.interface_model import database_guide as db
from vibrational_finder.interface_model.data_sources import (
    CONNECTION_TYPES, REST_FIELDS, mapping_cells, package_label, source_detail, source_name,
)
from vibrational_finder.interface_model.language import tr
from vibrational_finder.plugin_api.data import SourceConnection
from vibrational_finder.plugin_api.frontend import (
    CANCEL_SOURCE_OPERATION, CONNECT_SOURCE, DISCONNECT_SOURCE, LIST_SOURCE_SETTINGS, MAINTAIN_SOURCE,
    SET_SOURCE_ENABLED,
)
from vibrational_finder.services.rest_library_source import RestConnection, RestFieldMapping
from vibrational_finder.services.rest_mapping_preview import check_rest_mapping, check_rest_profile

from .language import caption, choices, heading, watch


class RestDialog(simpledialog.Dialog):
    def __init__(self, parent, connection=None):
        self.connection = connection
        self.inputs = {}
        super().__init__(parent, tr("Edit REST source" if connection else "Add REST source"))

    def body(self, parent):
        tabs = ttk.Notebook(parent)
        tabs.pack(fill="both", expand=True)
        fields = ttk.Frame(tabs, padding=8)
        preview = ttk.Frame(tabs, padding=8)
        tabs.add(fields, text=tr("Connection"))
        tabs.add(preview, text=tr("Check mapping"))
        fields.columnconfigure(1, weight=1)
        form = dict(self.connection.fields) if self.connection else asdict(RestFieldMapping())
        form["url"] = self.connection.location if self.connection else ""
        for index, (key, title, _placeholder) in enumerate(REST_FIELDS):
            caption(ttk.Label(fields), title).grid(row=index, sticky="w", padx=(0, 10), pady=2)
            entry = ttk.Entry(fields, width=52)
            entry.insert(0, form.get(key, ""))
            if key == "url" and self.connection is not None:
                entry.configure(state="readonly")
            entry.grid(row=index, column=1, sticky="ew", pady=2)
            self.inputs[key] = entry
        self.kind = form.get("default_kind", "raman")
        self.summary = ttk.Label(preview, text=tr("Paste a response below to check the mapping."),
                                 wraplength=560, justify="left")
        self.summary.pack(fill="x")
        self.sample = tk.Text(preview, height=8, width=62, wrap="word")
        self.sample.pack(fill="both", expand=True, pady=4)
        options = ttk.Frame(preview)
        options.pack(fill="x")
        self.sample_kind = ttk.Combobox(options, state="readonly", width=27)
        choices(self.sample_kind, ("Records response", "Separate profile response"))
        self.sample_kind.current(0)
        self.sample_kind.pack(side="left")
        caption(ttk.Button(options, command=self._check_mapping), "Check pasted JSON").pack(side="left", padx=4)
        self.report = tk.Text(preview, height=10, width=62, wrap="word", state="disabled")
        self.report.pack(fill="both", expand=True, pady=4)
        self.error = ttk.Label(parent, wraplength=560, justify="left")
        self.error.pack(fill="x")
        return self.inputs["url"]

    def _values(self):
        return {key: entry.get() for key, entry in self.inputs.items()} | {"default_kind": self.kind}

    def _check_mapping(self):
        config = self._values()
        text = self.sample.get("1.0", "end-1c")
        try:
            if self.sample_kind.current() == 1:
                rows = check_rest_profile(text, x_path=config["x_path"], y_path=config["y_path"])
                errors = sum(row.level == "error" for row in rows)
                summary = tr("Profile check: {n} errors. See the details below.").format(n=errors) if errors else tr(
                    "Profile checked: X and Y are usable.",
                )
            else:
                mapping = RestFieldMapping(**{key: config[key] for key in asdict(RestFieldMapping())})
                report = check_rest_mapping(text, mapping, endpoint=config["url"])
                rows = report.rows
                summary = tr("Checked {n} of {total} records · {invalid} with errors").format(
                    n=report.checked_records, total=report.total_records, invalid=report.invalid_records,
                )
        except (TypeError, ValueError) as exc:
            rows, summary = (), str(exc)
        self.summary.configure(text=summary)
        self.report.configure(state="normal")
        self.report.delete("1.0", "end")
        self.report.insert("1.0", "\n".join(
            " · ".join(mapping_cells(row))
            for row in rows
        ))
        self.report.configure(state="disabled")

    def validate(self):
        try:
            config = asdict(RestConnection(**self._values()))
        except (TypeError, ValueError) as exc:
            self.error.configure(text=str(exc))
            return False
        self.result = SourceConnection("rest", config.pop("url"), tuple(config.items()))
        return True


class RruffDownloadDialog(tk.Toplevel):
    def __init__(self, owner, guide, warning):
        super().__init__(owner)
        self.guide = guide
        self.warning = warning
        self.transient(owner)
        self.title("RRUFF")
        self.bind("<Escape>", lambda _: self.destroy())
        frame = ttk.Frame(self, padding=14)
        frame.pack(fill="both", expand=True)
        self.status = ttk.Label(frame, text=warning, wraplength=480)
        self.status.pack(fill="x")
        steps = ttk.Label(frame, wraplength=480, justify="left")
        watch(steps, "steps", lambda label: label.configure(text=guide.instructions()))
        steps.pack(fill="x", pady=8)
        link = ttk.Entry(frame, width=65)
        link.insert(0, guide.url)
        link.configure(state="readonly")
        link.pack(fill="x", pady=(0, 12))
        download = caption(ttk.Button(frame, command=self.open_browser), "Download in browser")
        download.pack(side="left")
        if not db.downloads_enabled():
            download.state(["disabled"])
        install = ttk.Button(frame, command=lambda: owner._install_file("rruff", guide.package, "install_zip", self))
        caption(install, "Install from ZIP…").pack(side="left", padx=6)
        caption(ttk.Button(frame, command=self.destroy), "Close").pack(side="right")
        self.grab_set()

    def open_browser(self):
        error = self.guide.open_browser(webbrowser.open)
        self.status.configure(text=error or self.warning)


class SourceSettingsWindow(tk.Toplevel):
    def __init__(self, desktop):
        super().__init__(desktop.root)
        self.desktop = desktop
        self.view = desktop.view
        self.rows = {}
        self._shown = None
        self._selection = None
        self._package_by_source = {}
        self._jobs = set()
        self._progress = None
        self._rruff_dialog = None
        self._download = None
        self.title(tr("Spectroscopy databases"))
        self.geometry("900x550")
        self.minsize(670, 430)
        self.transient(desktop.root)
        self.bind("<Escape>", lambda _: self.destroy())
        frame = ttk.Frame(self, padding=10)
        frame.pack(fill="both", expand=True)
        bar = ttk.Frame(frame)
        bar.pack(fill="x", pady=(0, 8))
        self.connection_buttons = []
        for kind, label in CONNECTION_TYPES:
            button = caption(ttk.Button(bar, command=lambda key=kind: self._connect(key)), label)
            button.pack(side="left", padx=(0, 4))
            self.connection_buttons.append(button)
        self.refresh_button = caption(ttk.Button(bar, command=self.refresh), "Refresh")
        self.refresh_button.pack(side="right")
        self.filter = ttk.Combobox(bar, state="readonly", width=16)
        choices(self.filter, ("Main databases", "Built-in", "Plugins", "My sources"))
        self.filter.current(0)
        self.filter.pack(side="right", padx=5)
        self.filter.bind("<<ComboboxSelected>>", lambda _: self._render_table())
        columns = ("name", "status", "enabled", "count")
        area = ttk.Frame(frame)
        area.pack(fill="both", expand=True)
        self.table = ttk.Treeview(area, columns=columns, show="headings", selectmode="browse", height=7)
        for key, label, width in zip(columns, ("Database", "Status", "Use in search", "Count"), (330, 110, 100, 70)):
            heading(self.table, key, label)
            self.table.column(key, width=width, anchor="w" if key == "name" else "center", stretch=key == "name")
        scroll = ttk.Scrollbar(area, command=self.table.yview)
        self.table.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.table.pack(fill="both", expand=True)
        self.table.bind("<<TreeviewSelect>>", self._select)
        self.table.bind("<Double-1>", self._browse)
        self.status = ttk.Label(frame, wraplength=630, justify="left")
        self.status.pack(side="bottom", fill="x", pady=(6, 0))
        self.detail = ttk.Label(frame, wraplength=650, justify="left")
        self.detail.pack(fill="x", pady=5)
        self.buttons = ttk.Frame(frame)
        self.buttons.pack(fill="x")
        self.enabled = tk.BooleanVar(self)
        self.toggle = caption(ttk.Checkbutton(self.buttons, variable=self.enabled, command=self._toggle), "Use in search")
        self.toggle.pack(side="left")
        self.package = ttk.Combobox(self.buttons, width=25, state="readonly")
        self.package.bind("<<ComboboxSelected>>", self._remember_package)
        self.operations = ttk.Frame(frame)
        self.operations.pack(fill="x", pady=5)
        nav = ttk.Frame(frame)
        nav.pack(fill="x", pady=4)
        self.browse = caption(ttk.Button(nav, command=self._browse), "Search database")
        self.browse.pack(side="left")
        for label, command in (("Raman User Library", desktop.reference_library), ("Import reference card…", desktop.import_card),
                               ("Export User Library card…", desktop.export_card)):
            caption(ttk.Button(nav, command=lambda fn=command: (self.destroy(), fn())), label).pack(
                side="left", padx=4,
            )
        self.cancel_button = caption(ttk.Button(nav, command=self._cancel), "Cancel")
        self.cancel_button.pack(side="right")
        self.observe(desktop.view)
        watch(self, "database", SourceSettingsWindow._retranslate, initial=False)
        self.refresh()

    def _retranslate(self):
        self.title(tr("Spectroscopy databases"))
        self._shown = None
        self._render_table()

    def _submit(self, action, **arguments):
        if self.desktop._submit(action, **arguments):
            if self.desktop._last_job is not None:
                self._jobs = {self.desktop._last_job}
                params = arguments.get("parameters", {})
                if action == MAINTAIN_SOURCE and params.get("operation") in (
                        "update", "install_zip", "install_rds", "build_index", db.OPERATION):
                    self._archive_key = params.get("package") or db.SOURCES[0].package
                    self._show_progress()
            self.desktop.refresh()
        self.status.configure(text=self.desktop.status.get())

    def _show_progress(self):
        window = self._progress = tk.Toplevel(self)
        window.transient(self._rruff_dialog or self)
        if self._rruff_dialog is not None:
            window.grab_set()
        window.title(tr("Spectroscopy databases"))
        window.protocol("WM_DELETE_WINDOW", self._cancel)
        self._progress_label = ttk.Label(window, width=56, wraplength=420, text=tr("Preparing…"))
        self._progress_label.pack(fill="x", padx=16, pady=12)
        bar = ttk.Progressbar(window, mode="indeterminate")
        bar.pack(fill="x", padx=16)
        bar.start()
        ttk.Button(window, text=tr("Cancel"), command=self._cancel).pack(pady=12)

    def _show_rruff_guide(self, package, warning=""):
        if self._rruff_dialog is None:
            self._rruff_dialog = RruffDownloadDialog(self, db.RruffGuide(package), warning)
            self._rruff_dialog.bind("<Destroy>", self._guide_closed)
        return self._rruff_dialog

    def _guide_closed(self, event):
        if event.widget is self._rruff_dialog:
            self._rruff_dialog = None

    def _update_progress(self, job):
        if job.status in ("running", "queued"):
            self._progress_label.configure(text=job.message or tr(job.label))
            return
        self._progress.destroy()
        self._progress = None
        if self._rruff_dialog is not None:
            if job.status == "finished":
                self._rruff_dialog.destroy()
            else:
                self._rruff_dialog.status.configure(text=tr(job.message))
                self._rruff_dialog.grab_set()
        warning = db.download_warning(job.message)
        if db.manual_download_needed(job.message):
            self._show_rruff_guide(self._archive_key, warning)
        elif warning:
            messagebox.showwarning(tr("Spectroscopy databases"), warning, parent=self)

    def refresh(self):
        self._submit(LIST_SOURCE_SETTINGS)

    def request_download(self, choices):
        # The frontend only accepts source IDs returned by the latest list job.
        self.observe(self.desktop.view)
        self._download = choices
        self._start_download_if_ready()

    def _start_download_if_ready(self):
        if self._download is None:
            return
        if any(job.status in ("queued", "running") for job in self.view.jobs):
            return
        choices, self._download = self._download, None
        if not choices or not db.downloads_enabled() or MAINTAIN_SOURCE not in self.desktop.active_actions:
            self.status.configure(text=tr(db.UNAVAILABLE))
            return
        self.filter.current(0)
        self._selection = choices[0].source_id
        for choice in choices:
            if choice.package:
                self._package_by_source[choice.source_id] = choice.package
        self._shown = None
        self._render_table()
        self._submit(MAINTAIN_SOURCE, parameters=db.download_parameters(choices))

    def _connect(self, kind, row=None):
        if kind == "rest":
            config = RestDialog(self, row.connection if row else None).result
        elif kind == "json":
            url = simpledialog.askstring(tr("Add spectroscopy catalog"),
                                         tr("Direct HTTPS URL of a Raman JSON catalog:"), parent=self)
            config = SourceConnection(kind, url) if url else None
        else:
            path = (filedialog.askdirectory(parent=self, title=tr("Add spectroscopy folder"), mustexist=True)
                    if kind == "folder" else filedialog.askopenfilename(
                        parent=self, title=tr("Add spectroscopy library"), filetypes=[("CSV", "*.csv")],
                    ))
            config = SourceConnection(kind, path) if path else None
        if config:
            self._submit(CONNECT_SOURCE, source_connection=config, reference_source_id=row.id if row else None)

    def _current(self):
        return self.rows.get(self._selection)

    def _toggle(self):
        if self._selection:
            self._submit(SET_SOURCE_ENABLED, reference_source_id=self._selection, parameters={"enabled": self.enabled.get()})
            self._select()

    def _remember_package(self, _event=None):
        row = self._current()
        if row and self.package.current() >= 0:
            self._package_by_source[row.id] = row.packages[self.package.current()].key

    def _operate(self, key):
        row = self._current()
        if row is None:
            return
        if key == "edit":
            self._connect("rest", row)
            return
        if key == "website":
            if urlsplit(row.website).scheme in ("http", "https"):
                webbrowser.open(row.website)
            return
        if key == "disconnect":
            if messagebox.askyesno(tr("Disconnect library"),
                                   tr("Remove this source from Finder? Downloaded cache files will be kept."),
                                   parent=self, default="no"):
                self._submit(DISCONNECT_SOURCE, reference_source_id=row.id)
            return
        if key in ("clear", "clear_index"):
            question = "Delete downloaded cache files for {name}?" if key == "clear" else "Delete the derived line index for {name}?"
            if not messagebox.askyesno(tr("Database management"), tr(question).format(name=source_name(row.name)),
                                       parent=self, default="no"):
                return
        values = {"operation": key}
        selected = self.package.current()
        if key in {"browser_zip", "install_zip", "install_rds"} and 0 <= selected < len(row.packages):
            package = row.packages[selected].key
            if key == "browser_zip":
                if row.name == "RRUFF":
                    self._show_rruff_guide(package).open_browser()
                else:
                    webbrowser.open(db.archive_url(row.name, package))
                return
            self._install_file(row.id, package, key, self)
            return
        if key == "update" and 0 <= selected < len(row.packages):
            values["package"] = row.packages[selected].key
        self._submit(MAINTAIN_SOURCE, reference_source_id=row.id, parameters=values)

    def _install_file(self, source_id, package, key, parent):
        rds = key == "install_rds"
        path = filedialog.askopenfilename(parent=parent, title=tr("Install from RDS…" if rds else "Install from ZIP…"),
                                          filetypes=[("RDS", "*.rds *.RDS")] if rds else [("ZIP", "*.zip")])
        if path:
            self._submit(MAINTAIN_SOURCE, reference_source_id=source_id, paths=(path,),
                         parameters={"operation": key, "package": package})

    def _browse(self, _event=None):
        row = self._current()
        if row and row.id in self.desktop.sidebar.sources:
            self.desktop.sidebar.source.current(self.desktop.sidebar.sources.index(row.id))
            self.desktop.show_tab("elements")
            self.destroy()
            self.desktop.sidebar.query.focus_set()

    def _cancel(self):
        if self.view.jobs:
            self._submit(CANCEL_SOURCE_OPERATION, targets=(self.view.jobs[-1].target,))

    def show_group(self, plugins):
        if plugins or self.filter.current() == 2:
            self.filter.current(2 if plugins else 0)
            self._render_table()

    def _render_table(self):
        from vibrational_finder.interface_model.data_sources import source_visible

        mode = ("main", "builtin", "plugin", "user")[max(0, self.filter.current())]
        visible = [row for row in self.rows.values() if source_visible(row.category, mode)]
        self.table.delete(*self.table.get_children())
        for row in visible:
            self.table.insert("", "end", iid=row.id, values=(source_name(row.name), tr(row.status.capitalize()),
                                                             "✓" if row.enabled else "—",
                                                             row.count if row.count is not None else "—"))
        if self._selection not in {item.id for item in visible}:
            self._selection = visible[0].id if visible else None
        if self._selection is not None:
            self.table.selection_set(self._selection)
            self.table.see(self._selection)
        self._select()

    def _select(self, _event=None):
        self._selection = next(iter(self.table.selection()), None)
        row = self._current()
        actions = {item.id for item in self.view.actions}
        state = (row, actions.intersection({SET_SOURCE_ENABLED, MAINTAIN_SOURCE, CONNECT_SOURCE, DISCONNECT_SOURCE}))
        if state != self._shown:
            self._shown = state
            self.enabled.set(row is not None and row.enabled)
            self.detail.configure(text="\n".join(filter(None, (tr(row.description), source_detail(row.name, row.detail)))) if row else "")
            self.toggle.state(["!disabled" if row and SET_SOURCE_ENABLED in actions else "disabled"])
            self.package.pack_forget()
            if row and row.packages:
                self.package.configure(values=[package_label(p) for p in row.packages])
                self.package.current(next((i for i, item in enumerate(row.packages)
                                           if item.key == self._package_by_source.get(row.id)), 0))
                self.package.pack(side="right")
            for button in self.operations.winfo_children():
                button.destroy()
            for index, op in enumerate(row.operations if row else ()):
                needed = {"edit": CONNECT_SOURCE, "disconnect": DISCONNECT_SOURCE}.get(op.id, MAINTAIN_SOURCE)
                enabled = op.available and (op.id == "website" or needed in actions)
                button = caption(ttk.Button(self.operations, command=lambda key=op.id: self._operate(key)), op.label)
                button.state(["!disabled" if enabled else "disabled"])
                button.grid(row=index // 4, column=index % 4, sticky="ew", padx=(0, 4), pady=2)
        self.browse.state(["!disabled" if row and row.id in self.desktop.sidebar.sources else "disabled"])

    def observe(self, view):
        previous = self.view
        self.view = view
        rows = {row.id: row for row in view.source_settings}
        preferred = view.source_selection if previous.source_selection != view.source_selection else None
        if rows != self.rows or preferred:
            self.rows = rows
            if preferred in rows:
                self._selection = preferred
                self.filter.current(2 if rows[preferred].category == "plugin" else 0)
            self._render_table()
        else:
            self._select()
        actions = {item.id for item in view.actions}
        for button in self.connection_buttons:
            button.state(["!disabled" if CONNECT_SOURCE in actions else "disabled"])
        self.refresh_button.state(["!disabled" if LIST_SOURCE_SETTINGS in actions else "disabled"])
        self.cancel_button.state(["!disabled" if CANCEL_SOURCE_OPERATION in actions else "disabled"])
        if view.jobs and view.jobs[-1].target in self._jobs:
            self.status.configure(text=self.desktop.status.get())
            if self._progress is not None:
                self._update_progress(view.jobs[-1])
        if self._download is not None:
            self.after_idle(self._start_download_if_ready)
