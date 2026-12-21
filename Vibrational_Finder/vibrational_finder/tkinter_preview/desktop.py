"""Tk rendering of the familiar Raman Finder workspace."""

from __future__ import annotations

from importlib.util import find_spec
import tkinter as tk
from pathlib import Path

from vibrational_finder.core.app_paths import host_root
from vibrational_finder.tkinter_preview.language import caption, heading as heading_text, menu_label, watch
from vibrational_finder.apps.frontend_presentation import present_frontend
from vibrational_finder.apps.interface_settings import read_scale
from vibrational_finder.interface_model.commands import Command
from vibrational_finder.interface_model.workspace_actions import VISIBILITY
from vibrational_finder.interface_model.phases import CANDIDATES, PHASE_ACTIONS
from vibrational_finder.interface_model.language import load_saved_language, status_text, tr
from tkinter import filedialog, messagebox, simpledialog, ttk

from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.plugin_api.frontend import (
    BACKGROUND_APPLY, BACKGROUND_PREVIEW, BACKGROUND_UNDO, SAVE_PROJECT, UNDO_IMPORT, FETCH_REFERENCE,
    ACCEPT_PHASE, BAND_SEARCH_RESULTS, RUN_BAND_SEARCH, LIST_REFERENCE_SOURCES,
    FrontendCommand, FrontendHost, FrontendView,
)

from vibrational_finder.plugin_api.data import ReferenceFetchRequest, ReferenceSearchRequest
from . import appearance
from .controls import PlotControls, Toolbar
from .plot import SpectrumPlot
from .reference_files import (
    IMPORT_REFERENCE, LIST_FORMATS, SEARCH_REFERENCES, ReferenceFileActions, export_filename,
)
from .sidebar import AnalysisSidebar


OPEN, IMPORT, SELECT = "raman.project.open", "raman.spectrum.import", "raman.spectrum.select"


class _ReferencePicker(simpledialog.Dialog):
    def __init__(self, parent, candidates, has_more):
        self.candidates = candidates
        self.has_more = has_more
        super().__init__(parent, title=tr("Choose a User Library card"))

    def body(self, frame):
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)
        text = tr("Select the reference to export.")
        if self.has_more:
            text += " " + tr("Only the first 100 matches are shown; narrow your search for more.")
        ttk.Label(frame, text=text, wraplength=480).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))
        self.cards = tk.Listbox(frame, width=62, height=min(12, len(self.candidates)), exportselection=False)
        self.cards.grid(row=1, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=self.cards.yview)
        scrollbar.grid(row=1, column=1, sticky="ns")
        self.cards.configure(yscrollcommand=scrollbar.set)
        for item in self.candidates:
            name = item.name or item.formula or tr("Unnamed reference")
            self.cards.insert(tk.END, f"{name}  ·  {item.formula}" if item.formula and item.formula != name else name)
        self.cards.selection_set(0)
        self.cards.bind("<Double-Button-1>", self.ok)
        return self.cards

    def validate(self):
        return bool(self.cards.curselection())

    def apply(self):
        self.result = self.candidates[self.cards.curselection()[0]].key


class RamanDesktop:
    """Translate widget events into core commands; keep graph state local."""

    def __init__(self, root: tk.Tk, host: FrontendHost) -> None:
        self.root, self.host = root, host
        self.view: FrontendView | None = None
        self.preferences = appearance.read_preferences()
        self.interface_scale = read_scale()
        self._settings = self._setup_process = None
        self._manager = None
        self._sources = None
        self._catalog = self._catalog_job = self._fetch_job = None
        self._cards = {}
        self._preview_cards = {}
        self._rows = {}
        self._selection: ArtifactRef | None = None
        self._rendered_tree = None
        self._rendered_candidates = None
        self._targets: dict[str, ArtifactRef] = {}
        self._active_actions: frozenset[str] = frozenset()
        self._band_search_available = all(find_spec(pkg) for pkg in ("numpy", "scipy"))
        self._poll_id: str | None = None
        self.status = tk.StringVar(root, tr("Open a project or import a Raman spectrum."))
        self.cursor = tk.StringVar(root, "x: —     I: —")
        self._reference_files = ReferenceFileActions(
            host, defer=root.after_idle, status=self.status.set,
            choose_import=self._choose_reference_import_file,
            query_library=lambda: simpledialog.askstring(
                tr("Search User Library"), tr("Name or formula (leave blank to browse):"), parent=root,
            ),
            choose_card=lambda cards, more: _ReferencePicker(root, cards, more).result,
            choose_export=self._choose_reference_export_file,
        )
        self.presentation = present_frontend(host.describe_interface(), self)
        self._setup_window()
        self._build_workspace()
        watch(root, "desktop", lambda _: self._language_changed(), initial=False)
        root.protocol("WM_DELETE_WINDOW", self.close)

    def update_controller(self):
        from .updates import UpdateWindow
        if not hasattr(self, "_updates"):
            self._updates = UpdateWindow(self.root, self.plugins)
        return self._updates.controller

    def check_updates(self):
        self.update_controller().check()

    def _language_changed(self):
        if self.view is not None:
            self._apply(self.view)
        self.root.after_idle(self._arrange_menu)
        self.plot._queue_draw()

    def _setup_window(self) -> None:
        root = self.root
        root.title("Raman Phase Finder — Tk")
        width = max(720, min(1440, root.winfo_screenwidth() - 70))
        height = max(500, min(865, root.winfo_screenheight() - 110))
        root.geometry(f"{width}x{height}")
        root.minsize(min(970, width), min(605, height))
        root.columnconfigure(0, weight=1)
        root.rowconfigure(2, weight=1)
        icon = host_root() / "icon.png"
        if icon.is_file():
            root.iconphoto(True, tk.PhotoImage(master=root, file=str(icon)))
        appearance.apply_theme(root, self.preferences["theme"], self.interface_scale)
        self.menu_bar = ttk.Frame(root)
        self.menu_bar.grid(row=0, column=0, sticky="ew")
        menu = tk.Menu(root, tearoff=False)
        self._menu_overflow = menu
        self._menu_buttons = []
        self._native_menu = root.tk.call("tk", "windowingsystem") == "aqua"
        if self._native_menu:
            root.configure(menu=menu)
        modifier = "Command" if root.tk.call("tk", "windowingsystem") == "aqua" else "Control"
        self.menus = {}
        self._entries = []
        for group in self.presentation.menus:
            native = self.menus[group.id] = tk.Menu(menu, tearoff=False)
            if self._native_menu:
                menu.add_cascade(label=group.label, menu=native)
                menu_label(menu, group.label_key)
            else:
                button = caption(ttk.Menubutton(self.menu_bar, menu=native, style="Menu.TMenubutton"), group.label_key)
                self._menu_buttons.append(button)
                button.pack(side="left")
            for entry in group.entries:
                if entry.command is None:
                    native.add_separator()
                    continue
                callback = self.presentation.callback("menu." + group.id, entry.command)
                accelerator = ""
                if entry.shortcut:
                    root.bind(f"<{modifier}-KeyPress-{entry.shortcut.lower()}>", callback)
                    accelerator = ("Command+" if modifier == "Command" else "Ctrl+") + entry.shortcut
                native.add_command(label=entry.label, command=callback, accelerator=accelerator)
                menu_label(native, entry.label_key)
                self._entries.append((native, native.index("end"), entry.command))
        if not self._native_menu:
            self._more_menus = caption(ttk.Menubutton(self.menu_bar, menu=menu, style="Menu.TMenubutton"), "More")
        self._style_menus()

    def _arrange_menu(self):
        if self._native_menu:
            return
        remaining = self.menu_bar.winfo_width()
        if sum(b.winfo_reqwidth() for b in self._menu_buttons) > remaining:
            remaining -= self._more_menus.winfo_reqwidth()
        self._more_menus.pack_forget()
        menu = self._menu_overflow
        menu.delete(0, "end")
        for button, section in zip(self._menu_buttons, self.presentation.menus):
            remaining -= button.winfo_reqwidth()
            if remaining < 0:
                button.pack_forget()
                menu.add_cascade(label=section.label, menu=self.menus[section.id])
            elif not button.winfo_manager():
                button.pack(side="left")
        if menu.index("end") is not None:
            self._more_menus.pack(side="left")

    def _style_menus(self):
        style = ttk.Style(self.root)
        for menu in (*self.menus.values(), self._menu_overflow):
            menu.configure(font=style.lookup(".", "font"),
                           background=style.lookup(".", "background"), foreground=style.lookup(".", "foreground"),
                           activebackground=style.lookup("Treeview", "background", ("selected",)),
                           activeforeground=style.lookup(".", "foreground"))

    def _build_workspace(self) -> None:
        root = self.root
        self.toolbar = Toolbar(root, self)
        self.toolbar.grid(row=1, column=0, sticky="ew", padx=3, pady=(0, 5))
        self.buttons = self.toolbar.buttons
        self._editing = True
        self.buttons[Command.EDIT_LAYOUT].state(["selected"])
        self.open_button = self.buttons[Command.PROJECT_OPEN]
        self.import_button = self.buttons[Command.IMPORT_SPECTRUM]
        self.save_button = self.buttons[Command.PROJECT_SAVE]
        self.band_search_button = self.buttons[Command.BAND_SEARCH]

        self.workspace = ttk.Panedwindow(root, orient="horizontal")
        self.workspace.grid(row=2, column=0, sticky="nsew", padx=3)
        left = ttk.Frame(self.workspace, style="Frame.TFrame", padding=(5, 7))
        self.center = ttk.Panedwindow(self.workspace, orient="vertical")
        self.sidebar = AnalysisSidebar(
            self.workspace, presentation=self.presentation, search=self.search_library, setup=self.settings,
            submit=self._submit, redraw_plot=self._redraw_plot,
            preview=lambda params: self._submit(BACKGROUND_PREVIEW, parameters=params),
            apply=self.apply_background, undo=lambda: self._submit(BACKGROUND_UNDO),
            scientific=self._band_search_available and find_spec("pybaselines") is not None,
        )
        panes = {"project": left, "spectra": self.center, "analysis": self.sidebar}
        split = self.presentation.splits["workspace"]
        for key, weight in zip(split.pane_ids, split.stretch, strict=True):
            self.workspace.add(panes[key], weight=weight)
        self._layout_width = 0
        self._panel_sizes = None
        self.workspace.bind("<Configure>", self._initial_split)
        for pane in (self.workspace, self.center):
            pane.bind("<ButtonPress-1>", lambda _: None if self._editing else "break")
        self.workspace.bind("<ButtonRelease-1>", self._remember_panels)
        self._build_tree(left)
        center = ttk.Frame(self.center)
        lower = ttk.Frame(self.center)
        self.center.add(center, weight=3)
        self.center.add(lower, weight=1)
        center.columnconfigure(0, weight=1)
        center.rowconfigure(0, weight=1)
        self.plot = SpectrumPlot(center, on_cursor=self.cursor.set)
        self.plot.set_grid(self.preferences["grid"])
        self.plot.grid(row=0, column=0, sticky="nsew")
        self.controls = PlotControls(center, self)
        self.controls.grid(row=1, column=0, sticky="ew", pady=(5, 0))
        heading = ttk.Frame(lower, style="Header.TFrame")
        heading.pack(fill="x", pady=(0, 4))
        caption(ttk.Label(heading, style="Prototype.TLabel"), self.presentation.tables[CANDIDATES.id].label_key).pack(side="left")
        self.result_count = ttk.Label(heading, style="Prototype.TLabel")
        self.result_count.pack(side="right")
        self.accept_button = caption(ttk.Button(heading, command=self._accept_candidate, state="disabled"),
                                     PHASE_ACTIONS[ACCEPT_PHASE].label)
        self.next_button = caption(ttk.Button(heading, command=self.presentation.callback(
            "toolbar", Command.NEXT_COMPONENT)), "Next component")
        columns = tuple(c.label_key for c in self.presentation.tables[CANDIDATES.id].columns)
        results = ttk.Frame(lower)
        results.pack(fill="both", expand=True)
        self.candidates = ttk.Treeview(results, columns=columns, show="headings", height=5)
        for column, width in zip(columns, (110, 108, 198, 102, 70, 65)):
            heading_text(self.candidates, column, column)
            self.candidates.column(column, width=width, minwidth=42, stretch=column == columns[2])
        scroll = ttk.Scrollbar(results, command=self.candidates.yview)
        def scroll_state(first, last):
            if float(first) <= 0 and float(last) >= 1:
                scroll.pack_forget()
            elif not scroll.winfo_manager():
                scroll.pack(side="right", fill="y", before=self.candidates)
            scroll.set(first, last)
        self.candidates.configure(yscrollcommand=scroll_state)
        self.candidates.pack(side="left", fill="both", expand=True)
        self.candidates.bind("<<TreeviewSelect>>", self._choose_candidate)
        self.candidates.bind("<Double-1>", self._accept_candidate)
        self.candidates.bind("<Return>", lambda _: self._accept_candidate())

        footer = ttk.Frame(root)
        footer.grid(row=3, column=0, sticky="ew")
        ttk.Label(footer, textvariable=self.plot.frame_rate, padding=(8, 6)).pack(side="right")
        ttk.Label(footer, textvariable=self.status, padding=(10, 6)).pack(side="left", fill="x", expand=True)

    def _initial_split(self, event):
        if self._layout_width == event.width or event.width < 500 or event.height < 300:
            return
        first = not self._layout_width
        self._layout_width = event.width
        self.root.after_idle(lambda: self._size_panels(first))

    def _size_panels(self, first):
        width = self.workspace.winfo_width()
        left, right = self._panel_sizes or (round(width * .124), min(480, round(width * .28)))
        left = max(142, min(left, width // 5))
        right = max(300, min(right, width - left - 466))
        self.workspace.sashpos(0, left)
        self.workspace.sashpos(1, width - right - 6)
        if first:
            self.center.sashpos(0, round(self.center.winfo_height() * .72))
        available = width * 100 / self.interface_scale.text
        pad = 3 if available < 950 else 6 if available < 1110 else 12
        ttk.Style(self.root).configure("Menu.TMenubutton", padding=(pad, 8))
        self.root.after_idle(self._arrange_menu)

    def _remember_panels(self, _event):
        if self._editing:
            self._panel_sizes = (self.workspace.sashpos(0), self.workspace.winfo_width() - self.workspace.sashpos(1) - 6)

    def toggle_layout(self):
        self._editing = not self._editing
        self.buttons[Command.EDIT_LAYOUT].state(["selected" if self._editing else "!selected"])

    def _build_tree(self, left):
        self.add_series = caption(ttk.Button(left, command=self._add_series), "+  Add series")
        self.add_series.pack(fill="x", pady=(0, 4))
        order = ttk.Frame(left)
        order.pack(fill="x", pady=(0, 7))
        self.order_label = caption(ttk.Label(order), "Order")
        self.order_label.pack(side="left")
        self.order_buttons = {}
        for command, label in ((Command.MOVE_DOWN, "Down"), (Command.MOVE_UP, "Up")):
            button = caption(ttk.Button(order, command=lambda c=command: self._move(c)), label)
            button.pack(side="right", padx=1)
            self.order_buttons[command] = button
        order.bind("<Configure>", lambda event: self._arrange_order(event.width))
        watch(order, "order", lambda frame: self._arrange_order(frame.winfo_width()), initial=False)
        caption(ttk.Label(left, style="Prototype.TLabel"), "Data").pack(fill="x", ipady=5)
        self.tree = ttk.Treeview(left, show="tree", selectmode="browse")
        self.tree.column("#0", width=145, minwidth=90)
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self._tree_selected)
        self.tree.bind("<Button-1>", self._check_spectrum)
        self.tree.bind("<Button-3>", self._series_menu)
        self.tree.bind("<space>", lambda _: self._toggle(self.tree.focus()))
        self._series_refs = {}
        self._checks = []
        for color in ("#855769", "#c8324b"):
            icon = tk.PhotoImage(master=left, width=17, height=15)
            icon.put(color, to=(1, 1, 15, 15))
            if self._checks:
                for i in range(9):
                    y = 7 + i if i < 3 else 13 - i
                    icon.put("#ffffff", to=(4+i, y, 5+i, y+2))
            else:
                icon.put("#251017", to=(2, 2, 14, 14))
            self._checks.append(icon)

    def _arrange_order(self, width):
        compact = width < 152 * max(self.interface_scale.text, self.interface_scale.buttons) / 100
        for key, label, arrow in ((Command.MOVE_UP, "Up", "↑"), (Command.MOVE_DOWN, "Down", "↓")):
            self.order_buttons[key].configure(text=arrow if compact else tr(label))
        if compact and width < 120 * self.interface_scale.text / 100:
            self.order_label.pack_forget()
        elif not self.order_label.winfo_manager():
            self.order_label.pack(side="left")

    def edit(self, command, target=None, **params):
        if self._submit(command, targets=(target,) if target else (), parameters=params):
            self.refresh()

    def _add_series(self):
        name = simpledialog.askstring(tr("Add series"), tr("Add series"), parent=self.root)
        if name and name.strip():
            self.edit(Command.ADD_SERIES, name=name.strip())

    def _move(self, command):
        iid = self.tree.focus()
        target = self._targets.get(iid) or self._series_refs.get(iid)
        if target:
            self.edit(command, target)

    def _series_menu(self, event):
        target = self._targets.get(self.tree.identify_row(event.y))
        if not target or not self.view.workspace:
            return
        menu = tk.Menu(self.tree, tearoff=False)
        menu.add_command(label=tr("No series"), command=lambda: self.edit(Command.MOVE_TO_SERIES, target, series=""))
        for group in self.view.workspace.series:
            menu.add_command(label=group.name, command=lambda key=group.id: self.edit(
                Command.MOVE_TO_SERIES, target, series=key))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.destroy()

    def _check_spectrum(self, event):
        if "image" in self.tree.identify_element(event.x, event.y):
            return self._toggle(self.tree.identify_row(event.y))

    def _toggle(self, iid):
        target = self._targets.get(iid)
        if target and self.view.workspace:
            self.edit(VISIBILITY, target, visible=target.id not in self.view.workspace.checked)
            return "break"

    def _render_tree(self, title, spectra):
        workspace = self.view.workspace
        groups = workspace.series if workspace else ()
        checked = workspace.checked if workspace else frozenset()
        key = title, spectra, groups, checked, tr("No series")
        if key == self._rendered_tree:
            return
        self._rendered_tree = key
        self.tree.delete(*self.tree.get_children())
        self._targets.clear()
        self._series_refs.clear()
        group = self.tree.insert("", "end", text=title, open=True, iid="project")
        parents = {}
        for item in groups:
            iid = self.tree.insert(group, "end", text=item.name, open=True)
            self._series_refs[iid] = ArtifactRef("series", item.id)
            parents.update(dict.fromkeys(item.members, iid))
        unassigned = None
        for index, row in enumerate(spectra.rows if spectra else (), start=1):
            if row.target is None:
                continue
            parent = parents.get(row.target.id)
            if not parent:
                if not unassigned:
                    unassigned = self.tree.insert(group, "end", text=tr("No series"), open=True)
                parent = unassigned
            iid = self.tree.insert(parent, "end", text=f"{index:02}  {row.cells[0] or 'Spectrum'}",
                                   image=self._checks[row.target.id in checked])
            self._targets[iid] = row.target

    @property
    def active_actions(self):
        if self._band_search_available:
            return self._active_actions
        return self._active_actions - {RUN_BAND_SEARCH}

    def fullscreen(self):
        self.root.attributes("-fullscreen", not self.root.attributes("-fullscreen"))
        self.root.bind("<Escape>", lambda _: self.root.attributes("-fullscreen", False))

    def show_tab(self, key):
        self.sidebar.tabs.select(self.sidebar.pages[key])

    def fit_plot(self):
        self.plot.fit()

    def import_card(self):
        self._reference_files.import_card(self.view)

    def export_card(self):
        self._reference_files.export_card(self.view)

    def databases(self):
        if self._sources is not None and self._sources.winfo_exists():
            self._sources.winfo_toplevel().lift()
            return
        window = tk.Toplevel(self.root)
        window.title(tr("Manage databases"))
        window.transient(self.root)
        pane = ttk.Frame(window, padding=12)
        pane.pack(fill="both", expand=True)
        table = self._sources = ttk.Treeview(pane, columns=("source", "status", "count"),
                                             show="headings", selectmode="browse", height=5)
        for key, label in zip(table["columns"], ("Source", "Status", "Count")):
            table.heading(key, text=tr(label))
        table.pack(fill="both", expand=True)

        def choose(_event=None):
            if table.selection():
                self.sidebar.source.current(self.sidebar.sources.index(table.selection()[0]))
                self.show_tab("elements")
                window.destroy()
                self.sidebar.query.focus_set()

        table.bind("<Double-1>", choose)
        table.bind("<Return>", choose)
        window.bind("<Escape>", lambda _: window.destroy())
        caption(ttk.Button(pane, command=choose), "Search database").pack(side="right", pady=(8, 0))
        for label, action in (("Import reference card…", self.import_card),
                              ("Export User Library card…", self.export_card)):
            caption(ttk.Button(pane, command=lambda fn=action: (window.destroy(), fn())), label).pack(
                side="left", pady=(8, 0), padx=(0, 5))
        self._submit(LIST_REFERENCE_SOURCES)
        self.refresh()

    def context_help(self):
        button = self.buttons[Command.CONTEXT_HELP]
        button.state(["!selected" if button.instate(["selected"]) else "selected"])
        if button.instate(["selected"]):
            self.status.set(tr("Click a control to explain it without running its command"))
        elif self.view:
            self._update_status(self.view)

    def show_help(self, topic=None):
        window = tk.Toplevel(self.root)
        window.title(tr("Help"))
        window.transient(self.root)
        window.bind("<Escape>", lambda _: window.destroy())
        pane = ttk.Frame(window, padding=14)
        pane.pack(fill="both", expand=True)
        for i, item in enumerate((topic,) if topic else self.presentation.toolbar):
            if not topic and not self.presentation.supports(item.command):
                continue
            description = tr(item.tooltip).split("\n")[-1]
            if not self.presentation.supports(item.command):
                description += "\n" + tr("Not yet available in this interface.")
            if item.command == Command.ADD_REFERENCE:
                description = tr("Import reference card…")
            ttk.Label(pane, text=item.label, style="Title.TLabel").grid(row=i, column=0, sticky="w", pady=4)
            ttk.Label(pane, text=description, wraplength=390).grid(row=i, column=1, sticky="w", padx=(18, 0))
        caption(ttk.Button(pane, command=window.destroy), "Close").grid(column=1, sticky="e", pady=(10, 0))

    def submit(self, action):
        return self._submit(action)

    def refresh(self) -> None:
        revision = self.view.revision if self.view else None
        view = self.host.read_view(revision)
        if view is not None:
            self._apply(view)

    def start_polling(self) -> None:
        self.refresh()
        self._poll_id = self.root.after(140, self.start_polling)

    def _apply(self, view: FrontendView) -> None:
        self.view = view
        self._active_actions = frozenset(action.id for action in view.actions)
        for action, button in self.buttons.items():
            button.state(["!disabled" if self.presentation.enabled(action) else "disabled"])
        for menu, index, action in self._entries:
            menu.entryconfigure(index, state="normal" if self.presentation.enabled(action) else "disabled")
        spectra = next((table for table in view.tables if table.id == "raman.spectra"), None)
        title = view.project_title or "Raman Phase Finder Project"
        self._render_tree(title, spectra)
        for command, button in ((Command.ADD_SERIES, self.add_series), *self.order_buttons.items()):
            button.state(["!disabled" if command in self.active_actions else "disabled"])
        self.controls.refresh()
        self._sync_selection()
        self._redraw_plot()
        self.sidebar.set_view(view)
        if self._sources is not None and self._sources.winfo_exists():
            table = self._sources
            for source in view.reference_sources:
                if source.id in self.sidebar.sources:
                    if not table.exists(source.id):
                        table.insert("", "end", iid=source.id)
                    table.item(source.id, values=(tr(source.name), tr(source.status.replace("_", " ").capitalize()),
                                                  source.count if source.count is not None else "—"))
            current = self.sidebar.sources[self.sidebar.source.current()]
            if not table.selection() and table.exists(current):
                table.selection_set(current)
        self._update_status(view)
        self._display_results(view)
        self.next_button.state(["!disabled" if self.presentation.enabled(Command.NEXT_COMPONENT) else "disabled"])
        self._accept_state()
        self._reference_files.observe(view)

    def _update_status(self, view):
        if view.jobs:
            job = view.jobs[-1]
            state = status_text(job.message or job.status.capitalize())
            self.status.set(f"{tr(job.label)} · {state}")
        elif view.context.spectrum is not None:
            title = view.project_title or "Raman Phase Finder Project"
            self.status.set(tr("{n} points").replace("{n}", f"{len(view.context.spectrum.x):,}") + f" · {title}")
        else:
            self.status.set(tr("Open a project or import a Raman spectrum."))

    def plugins(self, *, browse=False):
        from .plugin_manager import open_manager
        if self._manager and self._manager.winfo_exists():
            self._manager.lift()
        else:
            self._manager = open_manager(self.root)
        if browse:
            self._manager.check_updates()

    def settings(self):
        if self._settings and self._settings.winfo_exists():
            self._settings.lift()
            return
        from .settings import InterfaceDialog
        self._settings = InterfaceDialog(self)

    def apply_settings(self, preferences, scale):
        self.preferences = preferences
        self.interface_scale = scale
        appearance.apply_theme(self.root, preferences["theme"], scale)
        self._style_menus()
        self.toolbar.recolor()
        self.sidebar.redraw()
        self.plot.set_grid(preferences["grid"])
        self._size_panels(False)
        self.controls._arrange(self.controls.winfo_width())

    def configure_components(self):
        if self._setup_process is not None:
            self.status.set(tr("Configuration is already open."))
            return
        try:
            self._setup_process = appearance.launch_setup()
        except OSError as exc:
            messagebox.showerror(tr("Settings"), str(exc), parent=self.root)
            return
        self._settings.destroy()
        self.status.set(tr("Configuration is open."))

        def poll():
            code = self._setup_process.poll()
            if code is None:
                self.root.after(350, poll)
                return
            self._setup_process = None
            if not code:
                load_saved_language()
            self.status.set(tr("Configuration failed.") if code else tr("Language changes immediately. Other changes apply at next launch."))
        poll()

    def save_project(self, *, save_as=False):
        if SAVE_PROJECT not in self._active_actions:
            return
        if not save_as and self.view.project_has_path:
            self._submit(SAVE_PROJECT)
            return
        path = filedialog.asksaveasfilename(parent=self.root, title=tr("Save project as…"),
                                           defaultextension=".rpff", filetypes=(("Raman", "*.rpff"),),
                                           confirmoverwrite=False)
        if path:
            if Path(path).exists():
                messagebox.showwarning(tr("Save project"), tr("Choose a new file name."), parent=self.root)
            else:
                self._submit(SAVE_PROJECT, paths=(path,))

    def apply_background(self):
        if self.view and self.view.background_preview is not None:
            self._submit(BACKGROUND_APPLY, targets=(self.view.background_preview,))

    def search_library(self, source, text, filters):
        query = ReferenceSearchRequest(text=text, limit=200,
            required_elements={k for k, v in filters.items() if v == "required"},
            excluded_elements={k for k, v in filters.items() if v == "excluded"})
        if self._submit(SEARCH_REFERENCES, reference_source_id=source, reference_query=query):
            self._catalog_job = self._last_job

    def _redraw_plot(self):
        if not self.view:
            return
        flags = self.sidebar.layers
        visible = tuple(layer for layer in self.view.layers if layer.id not in flags or flags[layer.id].get())
        fitted = any(layer.id == "raman.phase.residual" for layer in self.view.layers)
        experiment = not fitted or flags["raman.phase.experiment"].get()
        workspace = self.view.workspace
        if workspace is None:
            self.plot.set_spectrum(self.view.context.spectrum, self.view.context.bands, visible, experiment=experiment)
            return
        primary = workspace.traces[0] if workspace.traces else None
        is_active = primary and self.view.active_spectrum and primary.id == self.view.active_spectrum.id
        self.plot.set_title(primary.name if primary else "")
        self.plot.set_spectrum(primary.spectrum if primary else None,
                               self.view.context.bands if is_active else None, visible if is_active else (),
                               experiment=experiment if is_active else True, workspace=workspace,
                               original=self.view.context.spectrum if is_active else None)

    def phase_search(self, action):
        filters = self.sidebar._states
        query = ReferenceSearchRequest(text=self.sidebar.query.get(),
            required_elements={k for k, v in filters.items() if v == "required"},
            excluded_elements={k for k, v in filters.items() if v == "excluded"})
        if self._submit(action, reference_query=query):
            self._catalog = None

    def _accept_state(self):
        selected = self.candidates.selection()
        row = self._rows.get(selected[0]) if selected else None
        enabled = row and row.target and ACCEPT_PHASE in self._active_actions
        self.accept_button.state(["!disabled" if enabled else "disabled"])

    def _accept_candidate(self, event=None):
        selected = self.candidates.selection()
        if event is not None and (not selected or self.candidates.identify_row(event.y) != selected[0]):
            return
        row = self._rows.get(selected[0]) if selected else None
        if row and row.target and self._submit(ACCEPT_PHASE, targets=(row.target,)):
            self.refresh()

    def _choose_candidate(self, _event):
        selected = self.candidates.selection()
        self._accept_state()
        if selected and (row := self._rows.get(selected[0])):
            self.plot.set_reference_lines(p for iid in selected if iid in self._rows for p in self._rows[iid].markers)
            name = row.cells[2]
            lines = ", ".join(f"{p:g}" for p in row.markers)
            self.sidebar.details.configure(text=f"{name}\n{row.cells[1]}\n\n{lines} cm⁻¹")
        elif self._cards:
            self._preview_selection()
        else:
            self.plot.set_reference_lines()

    def _preview_selection(self):
        # Fetch one revision at a time through the session worker. Never keep
        # profiles that are no longer selected or from a previous search.
        selected = [iid for iid in self.candidates.selection() if iid in self._cards]
        self._preview_cards = {iid: self._preview_cards[iid] for iid in selected if iid in self._preview_cards}
        cards = tuple(card for card in self._preview_cards.values() if card is not None)
        self.plot.set_reference_cards(cards)
        self.sidebar.show_card(cards[-1] if cards else None)
        if self._fetch_job is not None:
            return
        missing = next((iid for iid in selected if iid not in self._preview_cards), None)
        if missing is not None:
            candidate = self._cards[missing]
            fetch = ReferenceFetchRequest(candidate.key, candidate.revision)
            if self._submit(FETCH_REFERENCE, reference_fetch=fetch):
                self._fetch_job = self._last_job, missing
        elif cards:
            title = (cards[0].name or cards[0].formula or "—") if len(cards) == 1 else f"{tr('References')}: {len(cards)}"
            self.status.set(f"{title} · {sum(len(card.bands) for card in cards)} " + tr("lines"))

    def _display_results(self, view):
        job = view.jobs[-1] if view.jobs else None
        if job and job.status == "finished":
            if job.target == self._catalog_job:
                self._catalog_job = None
                self._catalog = view.reference_search
        if (job and self._fetch_job and job.target == self._fetch_job[0]
                and job.status not in {"queued", "running"}):
            _, iid = self._fetch_job
            self._fetch_job = None
            if self._catalog is view.reference_search and iid in self._cards:
                card = view.reference_card.card if job.status == "finished" and view.reference_card else None
                self._preview_cards[iid] = card if card and card.key == self._cards[iid].key else None
                self._preview_selection()
                if card is None:
                    self.status.set(tr("Reference unavailable"))
        if self._catalog is not view.reference_search:
            self._catalog = None
        table = next((item for item in view.tables if item.id == BAND_SEARCH_RESULTS), None)
        if table is None:
            table = next((item for item in view.tables if item.id == CANDIDATES.id), None)
        current = self._catalog if self._catalog is not None else table
        n = len(self._catalog.candidates) if self._catalog is not None else len(table.rows) if table else 0
        count = tr("{n} candidate" if n == 1 else "{n} candidates").replace("{n}", str(n))
        self.result_count.configure(text=f"{count}  Match")
        for button in (self.accept_button, self.next_button):
            if n and self._catalog is None and table and table.id == CANDIDATES.id:
                button.pack(side="right", padx=2)
            else:
                button.pack_forget()
        if current is self._rendered_candidates:
            return
        self._rendered_candidates = current
        self.candidates.delete(*self.candidates.get_children())
        self._cards.clear()
        self._preview_cards.clear()
        self._fetch_job = None
        self._rows.clear()
        self.plot.set_reference_lines()
        self.sidebar.show_card(None)
        if self._catalog is not None:
            rows = self._catalog.candidates
            for card in rows:
                iid = self.candidates.insert("", "end", values=(
                    card.key.source_id, card.formula or "", card.name or "", "—", "—", "—"))
                self._cards[iid] = card
            self.status.set(tr("First 200 results. Narrow the search.") if self._catalog.next_cursor else
                            f"{tr('References')}: {len(rows)}")
        elif table is not None:
            for row in table.rows:
                source, formula, compound, laser, score, gain = row.cells
                iid = self.candidates.insert("", "end", values=(
                    source, formula, compound, f"{laser:g}" if laser is not None else "—",
                    f"{score:.1f}" if score is not None else tr("Inactive"), gain or "—",
                ))
                if table.id == CANDIDATES.id:
                    self._rows[iid] = row

    def band_search(self):
        if self._submit(RUN_BAND_SEARCH):
            self._catalog = None

    def _submit(self, action: str, *, paths=(), targets=(), **kwargs) -> bool:
        if self.view is None or action not in self._active_actions:
            return False
        result = self.host.submit(FrontendCommand(action, self.view.revision, targets=targets, selected_paths=paths, **kwargs))
        self._last_job = getattr(result, "job", None)
        if result.message:
            self.status.set(tr(result.message))
        return result.status == "accepted"

    def _sync_selection(self):
        self._selection = self.view.active_spectrum
        iid = next((key for key, target in self._targets.items() if target == self._selection), None)
        if iid is not None and self.tree.selection() != (iid,):
            self.tree.selection_set(iid)
            self.tree.focus(iid)
        elif not iid and self.tree.selection():
            self.tree.selection_remove(*self.tree.selection())
        self.plot.set_title(self.tree.item(iid, "text")[4:] if iid else "")

    def _tree_selected(self, _event) -> None:
        items = self.tree.selection()
        if items and items[0] in self._series_refs:
            return
        ref = self._targets.get(items[0]) if items else None
        if ref != self._selection:
            if ref and self._submit(SELECT, targets=(ref,)):
                self.refresh()
            else:
                self._sync_selection()

    def open_project(self) -> None:
        if OPEN in self._active_actions:
            path = filedialog.askopenfilename(parent=self.root, title=tr("Open Raman project"),
                                               filetypes=((tr("Raman project"), "*.rpff"),))
            if path and self._submit(OPEN, paths=(path,)):
                self._selection = None
                self.plot.set_title("")

    def manage_instruments(self):
        from .instruments import instrument_dialog
        instrument_dialog(self.root)

    def import_spectrum(self) -> None:
        if IMPORT in self._active_actions:
            from vibrational_finder.io.xy_loader import supported_spectrum_extensions
            patterns = " ".join(f"*{suffix}" for suffix in supported_spectrum_extensions())
            path = filedialog.askopenfilename(parent=self.root, title=tr("Import Raman spectrum"),
                                               filetypes=((tr("Raman data"), patterns),
                                                          ("CSV / Excel", "*.csv *.xlsx"),
                                                          (tr("All files"), "*")))
            if not path:
                return
            from .instruments import instrument_dialog
            metadata = instrument_dialog(self.root, importing=True)
            if metadata is not None and self._submit(IMPORT, paths=(path,), parameters=metadata):
                self._selection = None
                self.plot.set_title("")

    def _choose_reference_import_file(self, filters):
        return filedialog.askopenfilename(parent=self.root, title=tr("Import Raman reference card"), filetypes=filters)

    def _choose_reference_export_file(self, card, filters):
        kind = tk.StringVar(self.root, filters[0][0])
        name = "".join(
            ch if ch.isalnum() or ch in " -_" else "_" for ch in (card.name or card.formula or "Raman reference")
        )[:64].strip() or "Raman reference"
        path = filedialog.asksaveasfilename(
            parent=self.root, title=tr("Export Raman reference card"), filetypes=filters,
            typevariable=kind, initialfile=name, confirmoverwrite=False,
        )
        return export_filename(path, filters, kind.get())

    def close(self) -> None:
        if self.view and self.view.project_modified and not messagebox.askokcancel(
            tr("Close"), tr("Close without saving project changes?"), parent=self.root
        ):
            return
        if self._poll_id is not None:
            self.root.after_cancel(self._poll_id)
        self.root.destroy()


class TkinterProvider:
    def run(self, host: FrontendHost, *, smoke_test: bool = False) -> int:
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            raise RuntimeError(f"Tkinter needs a desktop session: {exc}") from exc
        root.withdraw()
        try:
            desktop = RamanDesktop(root, host)
            desktop.start_polling()
            root.deiconify()
            root.update_idletasks()
            host.mark_ready()
            if not smoke_test:
                desktop.update_controller().schedule()
                root.mainloop()
        finally:
            try:
                root.destroy()
            except tk.TclError:
                pass
        return 0


provider = TkinterProvider()
