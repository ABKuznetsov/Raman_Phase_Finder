"""Tk rendering of the familiar Raman Finder workspace."""

from __future__ import annotations

from importlib.util import find_spec
from .label_input import ask_caption
from vibrational_finder.interface_model.project_tree_edit import frontend_tree, matching_rows
from os.path import lexists
import tkinter as tk
from pathlib import Path

from vibrational_finder.core.app_paths import host_root
from vibrational_finder.tkinter_preview.language import caption, heading as heading_text, menu_label, watch
from vibrational_finder.tkinter_preview.band_information_card import BandInformationCard
from vibrational_finder.apps.frontend_processing import PLOT_BAND_ACTIONS
from vibrational_finder.apps.frontend_presentation import present_frontend
from vibrational_finder.apps.interface_settings import read_scale
from vibrational_finder.interface_model.commands import Command
from vibrational_finder.interface_model.plot_appearance import appearance_form_values
from vibrational_finder.interface_model.plot_controls import PLOT_CONTROLS
from vibrational_finder.interface_model.processing import CALIBRATION_SECTION
from vibrational_finder.interface_model.project_tree_edit import delete_tree_prompt
from vibrational_finder.interface_model.project_close import ProjectClose
from vibrational_finder.interface_model.workspace_actions import APPEARANCE, VISIBILITY
from vibrational_finder.interface_model.phases import ACCEPTED, CANDIDATES, PHASE_ACTIONS
from vibrational_finder.interface_model.language import load_saved_language, status_text, tr
from vibrational_finder.interface_model.panels import ACCEPTED
from vibrational_finder.reference_export_work import reference_file_stem
from vibrational_finder.plot_view_commands import multi_legend_mode
from tkinter import filedialog, messagebox, simpledialog, ttk

from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.plugin_api.plot_bands import BAND_PREVIEW_LAYER
from vibrational_finder.plugin_api.frontend import (
    SAVE_PROJECT, FETCH_REFERENCE, EDIT_MEASUREMENT, MOVE_PLOT_LEGEND, SELECT_BAND, DELETE_PLOT_BAND,
    ACCEPT_PHASE, BAND_SEARCH_RESULTS, CANCEL_ANALYSIS, CANCEL_PLUGIN_ACTION, LIST_MATCH_METHODS,
    RUN_BAND_SEARCH, LIST_REFERENCE_SOURCES, CANCEL_PHASE_SEARCH, STOP_GAIN, RUN_GAIN, SET_PHASE_SEARCH_OPTIONS,
    FrontendCommand, FrontendHost, FrontendView,
)

from vibrational_finder.plugin_api.data import ReferenceFetchRequest, ReferenceSearchRequest
from vibrational_finder.plot_appearance_preferences import default_plot_appearance
from vibrational_finder.plot_settings import is_wavenumber_unit
from . import appearance
from .controls import PlotControls, Toolbar
from .plot import SpectrumPlot
from .reference_files import (
    SEARCH_REFERENCES, ReferenceFileActions, export_filename,
)
from .sidebar import AnalysisSidebar


OPEN, IMPORT, SELECT = "raman.project.open", "raman.spectrum.import", "raman.spectrum.select"


class _VersionPicker(simpledialog.Dialog):
    def __init__(self, parent, labels):
        self.labels = labels
        super().__init__(parent, tr("Project history"))

    def body(self, master):
        ttk.Label(master, text=tr("Choose a saved version. The latest is first.")).pack(pady=6)
        self.combo = ttk.Combobox(master, values=self.labels, width=38, state="readonly")
        self.combo.pack(fill="x", padx=8, pady=6)
        self.combo.current(0)
        return self.combo

    def apply(self):
        self.result = self.combo.current()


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


class _MatchPicker(simpledialog.Dialog):
    def __init__(self, parent, choices, text):
        self.choices, self.text = choices, text
        super().__init__(parent, tr("Plugin Match"))

    def body(self, frame):
        caption(ttk.Label(frame), "Scorer (local User Library only):").pack(anchor="w")
        self.scorer = ttk.Combobox(frame, state="readonly", values=list(self.choices), width=56)
        self.scorer.pack(fill="x", pady=(0, 8))
        self.scorer.current(0)
        caption(ttk.Label(frame), "Filter local reference cards by name or formula:").pack(anchor="w")
        self.query = ttk.Entry(frame)
        self.query.insert(0, self.text)
        self.query.pack(fill="x")
        return self.query

    def apply(self):
        self.result = self.choices[self.scorer.get()].method, self.query.get()


class _ReferenceFormatPicker(simpledialog.Dialog):
    def __init__(self, parent, formats):
        self.formats = formats
        super().__init__(parent, tr("Reference export"))

    def body(self, frame):
        ttk.Label(frame, text=tr("Format")).pack(anchor="w")
        labels = tuple(f"{tr(fmt.label)} ({fmt.suffix})" for fmt in self.formats)
        self.format = ttk.Combobox(frame, values=labels, width=38, state="readonly")
        self.format.pack(fill="x", pady=5)
        self.format.current(0)
        return self.format

    def apply(self):
        self.result = self.formats[self.format.current()]


class RamanDesktop:
    """Translate widget events into core commands; keep graph state local."""

    def __init__(self, root: tk.Tk, host: FrontendHost) -> None:
        self.root, self.host = root, host
        self.view: FrontendView | None = None
        self.preferences = appearance.read_preferences()
        self.interface_scale = read_scale()
        self._settings = self._setup_process = None
        self._plot_settings = None
        self._plot_appearance = default_plot_appearance()
        self._calibration_view = None
        self._manager = None
        self._sources = None
        self._reference_library = None
        self._source_choices_loaded = False
        self._results_window = None
        self._match_catalog_job = None
        self._catalog = self._catalog_job = self._fetch_job = None
        self._catalog_search = None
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
        self._close_after_save = None
        self._project_close = ProjectClose()
        self._noticed_job = None
        self._plugin_progress = None
        self._reference_export_directory = ""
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
        from .plugin_views import PluginViews

        self.plugin_views = PluginViews(self)
        root.bind("<Escape>", self._escape)
        watch(root, "desktop", lambda _: self._language_changed(), initial=False)
        root.protocol("WM_DELETE_WINDOW", self.close)
        from vibrational_finder.apps.frontend_phases import warm_search
        root.after_idle(warm_search)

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
        self.plugin_views.retranslate()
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
        self._shortcut_callbacks = {}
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
                self._shortcut_callbacks.setdefault(entry.command, callback)
                native.add_command(label=entry.label, command=callback)
                menu_label(native, entry.label_key)
                self._entries.append((native, native.index("end"), entry.command))
        if not self._native_menu:
            self._more_menus = caption(ttk.Menubutton(self.menu_bar, menu=menu, style="Menu.TMenubutton"), "More")
        self._style_menus()
        self.refresh_shortcuts()
        root.bind("<KeyPress>", self._dispatch_shortcut, add="+")

    def refresh_shortcuts(self):
        from vibrational_finder.interface_model import shortcuts
        values = shortcuts.read(shortcuts.commands(self.presentation.menus))
        self._shortcuts = {value: self._shortcut_callbacks[key] for key, value in values.items() if value}
        seen = set()
        for menu, index, key in self._entries:
            if key in values and key not in seen:
                menu.entryconfigure(index, accelerator=shortcuts.display(values[key]))
                seen.add(key)

    def _dispatch_shortcut(self, event):
        from vibrational_finder.interface_model.shortcuts import protect_text_entry
        from .settings import event_stroke
        value = event_stroke(event)
        if value not in self._shortcuts:
            return
        if event.widget.winfo_class() in ("Entry", "TEntry", "Text", "TCombobox", "TSpinbox", "Spinbox"):
            if protect_text_entry(value):
                return
        self._shortcuts[value]()
        return "break"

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
            submit=self._submit_panel, export_plot=self.export_figure, edit_measurement=self.edit_measurement,
            export_references=self.export_accepted_references,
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
        from .map_dialog import MapTabs
        self.map_tabs = MapTabs(self.center, self)
        center = self.map_tabs.spectrum
        self.lower = lower = ttk.Frame(self.center)
        self.center.add(self.map_tabs, weight=3)
        self.center.add(lower, weight=1)
        center.columnconfigure(0, weight=1)
        center.rowconfigure(0, weight=1)
        self.plot = SpectrumPlot(center, on_cursor=self.cursor.set, on_legend_move=self._move_legend,
                                 on_band_select=self._pick_plot_band, on_band_edit=self._edit_plot_band)
        self.plot.on_label_edit = self.edit_plot_appearance
        self.band_information_card = BandInformationCard(self.plot)
        self._legend_menu = tk.Menu(self.plot, tearoff=False)
        self._phase_legend_menu = tk.Menu(self._legend_menu, tearoff=False)
        self._legend_names = tk.BooleanVar(self.plot)
        self._legend_mode = tk.StringVar(self.plot)
        self.plot.bind_context_menu(self._plot_legend_menu)
        self.plot.set_appearance(self._plot_appearance)
        self.plot.grid(row=0, column=0, sticky="nsew")
        self.controls = PlotControls(center, self)
        self.controls.grid(row=1, column=0, sticky="ew", pady=(5, 0))
        heading = ttk.Frame(lower, style="Header.TFrame")
        heading.pack(fill="x", pady=(0, 4))
        caption(ttk.Label(heading, style="Prototype.TLabel"), self.presentation.tables[CANDIDATES.id].label_key).pack(side="left")
        self.result_count = ttk.Label(heading, style="Prototype.TLabel")
        self.result_count.pack(side="right")
        self.result_help = ttk.Button(heading, text="?", width=3, command=lambda: self.show_help("result"))
        self.result_help.pack(side="right", padx=3)
        self.more_references = caption(ttk.Button(heading, command=self._next_reference_page), "More references")
        self.stop_gain_button = caption(ttk.Button(heading, command=self._stop_gain), "Stop Gain")
        self.cancel_phase_button = caption(ttk.Button(heading, command=self.cancel_phase_search), "Cancel search")
        self.accept_button = caption(ttk.Button(heading, command=self._accept_candidate, state="disabled"),
                                     PHASE_ACTIONS[ACCEPT_PHASE].label)
        self.next_button = caption(ttk.Button(heading, command=self.presentation.callback(
            "toolbar", Command.NEXT_COMPONENT)), "Next component")
        columns = tuple(c.label_key for c in self.presentation.tables[CANDIDATES.id].columns)
        results = ttk.Frame(lower)
        results.pack(fill="both", expand=True)
        self.candidates = ttk.Treeview(results, columns=columns, show="headings", height=5)
        from .score_tips import ScoreTips
        self.score_tips = ScoreTips(self.candidates, self._rows)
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
        self._recovery = ttk.Button(footer, command=lambda: self.host.recovery_status(retry=True))
        self._recovery_state = None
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
        if len(self.workspace.panes())==3:
            self.workspace.sashpos(1, width - right - 6)
        if first and len(self.center.panes())==2:
            self.center.sashpos(0, round(self.center.winfo_height() * .72))
        available = width * 100 / self.interface_scale.text
        pad = 3 if available < 950 else 6 if available < 1110 else 12
        ttk.Style(self.root).configure("Menu.TMenubutton", padding=(pad, 8))
        self.root.after_idle(self._arrange_menu)

    def _remember_panels(self, _event):
        if self._editing and len(self.workspace.panes())==3:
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
        from .project_notes import ProjectNotes
        self.project_notes = ProjectNotes(left, self)
        self.tree = self.project_notes.tree
        self.tree.column("#0", width=145, minwidth=90)
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self._tree_selected)
        self.tree.bind("<Button-1>", self._check_spectrum)
        self.tree.bind("<ButtonRelease-1>", self._open_tree_map, add="+")
        self.tree.bind("<Double-1>", self._open_tree_result)
        self.tree.bind("<Button-3>", self._tree_menu_at)
        self.tree.bind("<Command-f>" if self.tree.tk.call("tk", "windowingsystem") == "aqua" else "<Control-f>",
                       self._find_measurement)
        self.tree.bind("<F2>", lambda _: self._tree_key(Command.RENAME_ITEM))
        self.tree.bind("<Delete>", lambda _: self._tree_key(Command.DELETE_ITEM))
        self.tree.bind("<space>", lambda _: self._toggle(self.tree.focus()))
        self._series_refs = {}
        self._tree_items = {}
        self._tree_programmatic = None
        self._tree_menu = tk.Menu(self.tree, tearoff=False)
        self._move_series_menu = tk.Menu(self._tree_menu, tearoff=False)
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
        partial = self._checks[0].copy()
        partial.put("#ffffff", to=(4, 7, 12, 9))
        self._checks.append(partial)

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
        name = ask_caption(tr("Add series"), tr("Add series"), parent=self.root)
        if name and name.strip():
            self.edit(Command.ADD_SERIES, name=name.strip())

    def _move(self, command):
        iid = self.tree.focus()
        target = self._targets.get(iid) or self._series_refs.get(iid)
        if target:
            self.edit(command, target)

    def _tree_key(self, action):
        item = self._tree_items.get(self.tree.focus())
        if item is not None:
            self._request_tree_edit(action, item, self.view)
        return "break"

    def _tree_menu_at(self, event):
        view = self.view
        item = self._tree_items.get(self.tree.identify_row(event.y))
        if item is None or view is None:
            return
        menu = self._tree_menu
        menu.delete(0, "end")
        menu.add_command(label=tr("Rename"), accelerator="F2",
                         command=lambda: self._request_tree_edit(Command.RENAME_ITEM, item, view),
                         state="normal" if Command.RENAME_ITEM in self.active_actions else "disabled")
        if item.target.kind == "spectrum" and view.workspace is not None:
            move = self._move_series_menu
            move.delete(0, "end")
            move.add_command(label=tr("No series"), command=lambda: self.edit(Command.MOVE_TO_SERIES, item.target, series=""))
            for group in view.workspace.series:
                move.add_command(label=group.name, command=lambda key=group.id: self.edit(
                    Command.MOVE_TO_SERIES, item.target, series=key))
            menu.add_cascade(label=tr("Move to series"), menu=move,
                             state="normal" if Command.MOVE_TO_SERIES in self.active_actions else "disabled")
        if item.deletable:
            menu.add_command(label=tr("Delete series" if item.target.kind == "series" else "Delete"), accelerator="Del",
                             command=lambda: self._request_tree_edit(Command.DELETE_ITEM, item, view),
                             state="normal" if Command.DELETE_ITEM in self.active_actions else "disabled")
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _request_tree_edit(self, action, item, view):
        if view is None or action not in self.active_actions or item not in view.project_tree:
            return
        deleting = action == Command.DELETE_ITEM
        if deleting and not item.deletable:
            return
        if self.host.read_view(view.revision) is not None:
            self.refresh()
            self.status.set(tr("The project tree changed. Select the item again."))
            return
        parameters = {}
        if deleting:
            title, detail = delete_tree_prompt(item.target.kind, item.name)
            if not messagebox.askyesno(title, detail, parent=self.root, default="no"):
                return
        else:
            name = ask_caption(tr("Rename"), tr("Name:"), initialvalue=item.name, parent=self.root)
            if not name or not name.strip() or name.strip() == item.name:
                return
            parameters["name"] = name
        receipt = self.host.submit(FrontendCommand(
            action, view.revision, targets=(item.target,), parameters=parameters,
        ))
        self.refresh()
        if receipt.status == "accepted":
            target = self.view.active_spectrum if deleting else item.target
            iid = next((iid for iid, node in self._tree_items.items() if node.target == target), "project")
            self._select_tree_row(iid)
        elif receipt.message:
            self.status.set(tr(receipt.message))

    def _check_spectrum(self, event):
        if "image" in self.tree.identify_element(event.x, event.y):
            return self._toggle(self.tree.identify_row(event.y))

    def _toggle(self, iid):
        if iid in self._series_refs and self.view.workspace:
            series = self._series_refs[iid]
            members = next((s.members for s in self.view.workspace.series if s.id == series.id), ())
            if members:
                self.edit(VISIBILITY, series, visible=not set(members).issubset(self.view.workspace.checked))
            return "break"
        target = self._targets.get(iid)
        if target and self.view.workspace:
            self.edit(VISIBILITY, target, visible=target.id not in self.view.workspace.checked)
            return "break"

    def _open_tree_result(self, event):
        ref = self._tree_results.get(self.tree.identify_row(event.y))
        if ref:
            self.plugin_views._show_result((ref,), tr("Plugin result"), self.root)
            return "break"

    def _open_tree_map(self, event):
        iid = self.tree.identify_row(event.y)
        if iid.startswith("map:"):
            self.raman_maps(self._map_indices[iid])
            return "break"

    def _find_measurement(self, _event):
        query = simpledialog.askstring(tr("Data"), tr("Name"), parent=self.root,
                                       initialvalue=getattr(self, "_tree_query", ""))
        if query and query.strip():
            self._tree_query = query
            rows = ((iid, node.name) for iid, node in self._tree_items.items()
                    if node.target.kind in ("series", "spectrum"))
            found = matching_rows(rows, query, self.tree.focus())
            if found:
                self.tree.see(found[0])
                self.tree.focus(found[0])
                self.tree.selection_set(found[0])
            else:
                self.tree.bell()
        return "break"

    def _render_tree(self, title, spectra):
        workspace = self.view.workspace
        groups = workspace.series if workspace else ()
        checked = workspace.checked if workspace else frozenset()
        nodes = {item.target: item for item in self.view.project_tree}
        project = next((node for node in self.view.project_tree if node.target.kind == "project"), None)
        from vibrational_finder.interface_model.scientific_results import spectrum_result_groups
        results = spectrum_result_groups(self.view.scientific_results)
        key = title, spectra, groups, results, self.view.map_series, tuple((n.target, n.name) for n in nodes.values()), tr("No series")
        if key == self._rendered_tree:
            if checked != self._tree_checked:
                model = frontend_tree(self.view)
                names = {node.target.id: node.name for node in nodes.values() if node.target.kind == "spectrum"}
                changes = [(f"spectrum:{uid}", label, int(uid in checked))
                           for uid, label in model.labels(checked, names)]
                changes.extend((f"series:{g.id}", *model.series_row(g.id, g.name, checked)) for g in groups)
                for iid, label, check in changes:
                    if label != self._row_labels[iid]:
                        self._row_labels[iid] = label
                        old = self._tree_items[iid]
                        self.tree.item(iid, text=("✎ " if old.note else "") + label, image=self._checks[check])
                self._tree_checked = checked
            for iid, old in self._tree_items.items():
                node = nodes[old.target]
                if node.note != old.note:
                    self._tree_items[iid] = node
                    self.tree.item(iid, text=("✎ " if node.note else "") + self._row_labels[iid])
            return
        self._tree_checked = checked
        self._rendered_tree = key
        previous = self._tree_items.get("project")
        same_project = project is not None and previous is not None and previous.target == project.target
        current = self.tree.focus() if same_project else ""
        expanded = {iid: self.tree.item(iid, "open") for iid in self._tree_items} if same_project else {}
        if same_project:
            for branch in ("2D map series", "3D map series"):
                if self.tree.exists(branch):
                    expanded[branch] = self.tree.item(branch, "open")
        if same_project and self.tree.exists("no-series"):
            expanded["no-series"] = self.tree.item("no-series", "open")
        self.tree.delete(*self.tree.get_children())
        self._targets.clear()
        self._series_refs.clear()
        self._tree_items.clear()
        group = self.tree.insert("", "end", text=title, open=expanded.get("project", True), iid="project")
        if project is not None:
            self._tree_items[group] = project
        model = frontend_tree(self.view)
        for item in groups:
            iid = f"series:{item.id}"
            label, state = model.series_row(item.id, item.name, checked)
            self.tree.insert(group, "end", text=label,
                             image=self._checks[state], open=expanded.get(iid, True), iid=iid)
            target = self._series_refs[iid] = ArtifactRef("series", item.id)
            if target in nodes:
                self._tree_items[iid] = nodes[target]
        unassigned = None
        labels = dict(model.labels(checked, {n.target.id: n.name for n in nodes.values() if n.target.kind == "spectrum"}))
        for row in spectra.rows if spectra else ():
            if row.target is None:
                continue
            parent = model.parents.get(row.target.id)
            if parent:
                parent = f"series:{parent}"
            if not parent:
                if not unassigned:
                    unassigned = self.tree.insert(group, "end", text=tr("No series"), iid="no-series",
                                                  open=expanded.get("no-series", True))
                parent = unassigned
            iid = self.tree.insert(parent, "end", text=labels[row.target.id],
                                   image=self._checks[row.target.id in checked], iid=f"spectrum:{row.target.id}",
                                   open=expanded.get(f"spectrum:{row.target.id}", False))
            self._targets[iid] = row.target
            if row.target in nodes:
                self._tree_items[iid] = nodes[row.target]
        from vibrational_finder.services.project_maps import map_groups
        self._tree_results = {}
        for source, name, entries in results:
            parent = "spectrum:" + source
            if self.tree.exists(parent):
                branch = self.tree.insert(parent, "end", text=name, open=True)
                for label, ref in entries:
                    self._tree_results[self.tree.insert(branch, "end", text=label)] = ref
        self._map_indices = {}
        for label, children in map_groups(self.view.map_series):
            branch = self.tree.insert(group, "end", text=tr(label), iid=label, open=expanded.get(label, True))
            for index, uid, name in children:
                iid = self.tree.insert(branch, "end", text=name, iid="map:" + uid)
                self._map_indices[iid] = index
        self._row_labels = {iid: self.tree.item(iid, "text") for iid in self._tree_items}
        for iid, node in self._tree_items.items():
            if node.note:
                self.tree.item(iid, text="✎ " + self._row_labels[iid])
        if current and self.tree.exists(current):
            self._select_tree_row(current)

    @property
    def active_actions(self):
        if self._band_search_available:
            return self._active_actions
        return self._active_actions - {RUN_BAND_SEARCH}

    def fullscreen(self):
        self.root.attributes("-fullscreen", not self.root.attributes("-fullscreen"))

    def _escape(self, _event):
        if Command.CANCEL_IMPORT in self._active_actions and self.view.jobs:
            self._submit_panel(Command.CANCEL_IMPORT, targets=(self.view.jobs[-1].target,))
        elif CANCEL_ANALYSIS in self._active_actions and self.view.jobs:
            self._submit_panel(CANCEL_ANALYSIS, targets=(self.view.jobs[-1].target,))
        elif CANCEL_PLUGIN_ACTION in self._active_actions:
            self.plugin_views.cancel()
        else:
            self.root.attributes("-fullscreen", False)

    def show_tab(self, key):
        self.sidebar.tabs.select(self.sidebar.pages[key])

    def open_axis_calibration(self):
        if Command.CALIBRATE_AXIS in self.active_actions:
            self.show_tab("processing")
            self.sidebar.processing.open_section(CALIBRATION_SECTION)

    def fit_plot(self):
        self.plot.fit()

    def import_card(self):
        self._reference_files.import_card(self.view)

    def export_card(self):
        self._reference_files.export_card(self.view)

    def export_accepted_references(self, view, targets):
        self._reference_files.export_accepted(view, targets, self._choose_accepted_export)

    def _choose_accepted_export(self, view, targets):
        formats = tuple(fmt for fmt in view.reference_formats if fmt.can_export)
        if not formats:
            return None
        fmt = _ReferenceFormatPicker(self.root, formats).result
        if fmt is None:
            return None
        title = tr("Reference export")
        directory = self._reference_export_directory
        if len(targets) > 1:
            path = filedialog.askdirectory(parent=self.root, title=tr("Export selected references…"), initialdir=directory)
            if path:
                self._reference_export_directory = path
                return fmt.suffix, path, False
            return None
        table = next((value for value in view.tables if value.id == ACCEPTED.id), None)
        row = next((entry for entry in table.rows if entry.target == targets[0]), None) if table else None
        if row is None:
            return None
        name = reference_file_stem(row.cells[1], "", "")
        path = filedialog.asksaveasfilename(
            parent=self.root, title=title, initialdir=directory, initialfile=name + fmt.suffix,
            filetypes=((tr(fmt.label), f"*{fmt.suffix}"),), defaultextension=fmt.suffix, confirmoverwrite=False,
        )
        if not path:
            return None
        if Path(path).suffix.lower() != fmt.suffix:
            path += fmt.suffix
        overwrite = lexists(path)
        if overwrite:
            if fmt.suffix not in {".rref", ".json"}:
                messagebox.showwarning(title, tr("A file already exists. Choose a new filename."), parent=self.root)
                return None
            if not messagebox.askyesno(title, tr("Replace {name}?").format(name=Path(path).name),
                                      parent=self.root, default="no"):
                return None
        self._reference_export_directory = str(Path(path).parent)
        return fmt.suffix, path, overwrite

    def reference_library(self, *, create=False, payload=None):
        from .reference_library import ReferenceLibraryWindow

        library = self._reference_library
        if library is None or not library.winfo_exists():
            self._reference_library = ReferenceLibraryWindow(self, create=create, payload=payload)
        else:
            library.lift()
            if create:
                library.create(payload=payload)
            else:
                library.search()

    def databases(self, *, download=None, plugins=False):
        from .source_settings import SourceSettingsWindow

        if self._sources is not None and self._sources.winfo_exists():
            self._sources.lift()
            self._sources.refresh()
        else:
            self._sources = SourceSettingsWindow(self)
        self._sources.show_group(plugins)
        if download is not None:
            self._sources.request_download(download)

    def _help_controller(self):
        if not hasattr(self, "_context_help"):
            from .learning_help import ContextHelpController
            self._context_help = ContextHelpController(self)
        return self._context_help

    def context_help(self):
        self._help_controller().toggle()

    def show_help(self, page="manual"):
        self._help_controller().open(page)

    def submit(self, action):
        if action in (Command.UNDO_PROJECT, Command.REDO_PROJECT, Command.PROJECT_NEW):
            if not self.project_notes.flush():
                return False
        return self._submit(action)

    def refresh(self) -> None:
        revision = self.view.revision if self.view else None
        if hasattr(self.host, "read_patch"):
            patch = self.host.read_patch(revision)
            if patch is not None:
                self._apply(patch.apply(self.view), patch)
            return
        view = self.host.read_view(revision)
        if view is not None:
            self._apply(view)

    def start_polling(self) -> None:
        self.refresh()
        if self._close_after_save is not None:
            job = self.view.jobs[-1] if self.view.jobs else None
            if not job or job.target != self._close_after_save:
                self._close_after_save = None
                self._project_close.abort()
            elif job.status not in ("queued", "running"):
                self._close_after_save = None
                if job.status == "finished" and self._project_close.saved(self.view.needs_save_on_close):
                    self._finish_close()
                    return
                self._project_close.abort()
                if job.status == "failed":
                    messagebox.showerror(tr("Save project"), tr(job.message), parent=self.root)
        if not self._source_choices_loaded and LIST_REFERENCE_SOURCES in self._active_actions:
            self._source_choices_loaded = self._submit(LIST_REFERENCE_SOURCES)
        if hasattr(self.host, "recovery_status"):
            from vibrational_finder.core.document_history import RECOVERY_LABELS
            state = self.host.recovery_status()
            if state != self._recovery_state:
                self._recovery_state = state
                if state == "durable":
                    self._recovery.pack_forget()
                else:
                    self._recovery.configure(text=tr(RECOVERY_LABELS[state]),
                                             state="normal" if state == "failed" else "disabled")
                    self._recovery.pack(side="right")
        self._poll_id = self.root.after(140, self.start_polling)

    def _apply(self, view: FrontendView, patch=None) -> None:
        self.view = view
        self.map_tabs.sync(view)
        self._active_actions = frozenset(action.id for action in view.actions)
        for action, button in self.buttons.items():
            button.state(["!disabled" if self.presentation.enabled(action) else "disabled"])
        for menu, index, action in self._entries:
            menu.entryconfigure(index, state="normal" if self.presentation.enabled(action) else "disabled")
        spectra = next((table for table in view.tables if table.id == "raman.spectra"), None)
        title = view.project_title or "Raman Phase Finder Project"
        tree_changed = patch is None or patch.affects("tables", "project_title", "scientific_results", "project_tree", "map_series", "workspace", "active_spectrum")
        if tree_changed:
            self._render_tree(title, spectra)
        for command, button in ((Command.ADD_SERIES, self.add_series), *self.order_buttons.items()):
            button.state(["!disabled" if command in self.active_actions else "disabled"])
        self.controls.refresh()
        if tree_changed:
            self._sync_selection()
        self.project_notes.sync()
        if patch is None or patch.affects("context", "workspace", "active_spectrum", "layers", "phase_editor",
                                          "processing_preview"):
            stored = view.workspace.appearance if view.workspace else default_plot_appearance()
            if self._plot_appearance != stored:
                self._plot_appearance = stored
                if self._plot_settings is not None and self._plot_settings.winfo_exists():
                    self._plot_settings.set_settings(stored)
            self._redraw_plot()
        self.plot.legends.set_models(view.legends, view.revision)
        self.plot.set_band_plot(view.band_plot, view.revision)
        previous_card = self.band_information_card.model
        self.band_information_card.set_view(view.band_card)
        if view.band_card is not None and (previous_card is None or view.band_card.target != previous_card.target):
            self.band_information_card.show_anchored()
        self.sidebar.set_view(view)
        self._update_status(view)
        self._display_results(view)
        self.next_button.state(["!disabled" if self.presentation.enabled(Command.NEXT_COMPONENT) else "disabled"])
        self._accept_state()
        self._reference_files.observe(view)
        if self._sources is not None and self._sources.winfo_exists():
            self._sources.observe(view)
        self.plugin_views.observe(view)
        if self._results_window is not None and self._results_window.winfo_exists():
            self._results_window.observe(view)
        if self._match_catalog_job and view.jobs and view.jobs[-1].target == self._match_catalog_job:
            job = view.jobs[-1]
            if job.status not in ("queued", "running"):
                self._match_catalog_job = None
                if job.status == "finished" and view.match_methods:
                    self.root.after_idle(lambda: self._choose_plugin_match(view))

    def _update_status(self, view):
        job = view.jobs[-1] if view.jobs else None
        event = getattr(job, "plugin_load", None)
        if event and job.status == "running":
            from vibrational_finder.plugins.loading import loading_title
            if self._plugin_progress is None:
                popup = self._plugin_progress = tk.Toplevel(self.root)
                popup.withdraw()
                popup.transient(self.root)
                popup.title(loading_title())
                popup.resizable(False, False)
                popup.protocol("WM_DELETE_WINDOW", popup.withdraw)
                frame = ttk.Frame(popup, padding=18)
                frame.pack(fill="both", expand=True)
                ttk.Label(frame, text=loading_title()).pack(anchor="w")
                self._plugin_label = ttk.Label(frame, wraplength=410)
                self._plugin_label.pack(anchor="w", pady=(8, 12))
                self._plugin_bar = ttk.Progressbar(frame, length=410)
                self._plugin_bar.pack(fill="x")
                x = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - 446) // 2)
                y = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - 140) // 2)
                popup.geometry(f"{x:+d}{y:+d}")
                popup.deiconify()
            self._plugin_label.configure(text=event.line)
            self._plugin_bar.configure(value=event.completed, maximum=event.total)
        elif self._plugin_progress is not None:
            self._plugin_progress.destroy()
            self._plugin_progress = None
        if view.map_count and view.context.spectrum is None and (
            not view.jobs or (view.jobs[-1].status == "finished" and not view.jobs[-1].message)
        ):
            self.status.set(tr("Maps in project · {n}   |   File → Raman maps (2D/3D)…").replace("{n}", str(view.map_count)))
        elif view.jobs:
            job = view.jobs[-1]
            state = status_text(job.message or job.status.capitalize())
            if job.status == "running" and job.completed is not None and job.total:
                state = f"{state} · {100 * job.completed / job.total:.0f}%"
            self.status.set(f"{tr(job.label)} · {state}")
            if job.details and job.target != self._noticed_job:
                self._noticed_job = job.target
                self.root.after_idle(lambda: messagebox.showwarning(
                    tr(job.label), tr(job.message) + "\n\n" + "\n".join(job.details), parent=self.root))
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
            self._manager = open_manager(self.root, libraries=lambda: self.databases(plugins=True))
        if browse:
            self._manager.check_updates()

    def settings(self):
        if self._settings and self._settings.winfo_exists():
            self._settings.lift()
            return
        from .settings import InterfaceDialog
        self._settings = InterfaceDialog(self)

    def plot_settings(self):
        from .plot_settings import PlotSettingsDialog

        if self._plot_settings and self._plot_settings.winfo_exists():
            self._plot_settings.lift()
        else:
            self._plot_settings = PlotSettingsDialog(self, self._plot_appearance)

    def edit_plot_appearance(self, changes):
        previous = appearance_form_values(self._plot_appearance)
        changes = {key: value for key, value in changes.items() if previous.get(key) != value}
        if not changes or self.view is None:
            return True
        workspace = self.view.workspace
        notice = ""
        if any(changes.get(key) == "nm" for key in ("bottom_axis_scale", "top_axis_scale")) and not (
            workspace and workspace.wavelength
        ):
            if (workspace and len(workspace.traces) == 1 and workspace.kind == "raman"
                    and self.view.measurement and self.view.measurement.target.id == workspace.traces[0].id
                    and is_wavenumber_unit(workspace.traces[0].spectrum.x_unit)):
                view = self.view
                laser = simpledialog.askfloat(tr("Raman excitation"), tr("Laser wavelength (nm)"),
                                              minvalue=.001, maxvalue=100000.,
                                              parent=self._plot_settings or self.root)
                if laser is None:
                    return False
                receipt = self.host.submit(FrontendCommand(
                    EDIT_MEASUREMENT, view.revision, targets=(view.measurement.target,), parameters={"laser_nm": f"{laser:g}"},
                ))
                if receipt.status != "accepted":
                    self.status.set(tr(receipt.message))
                    return False
                self.refresh()
            else:
                notice = "Wavelength labels appear when the plotted spectra have compatible measurement settings."
        if not self._submit(APPEARANCE, parameters=changes):
            return False
        self.refresh()
        if notice:
            self.status.set(tr(notice))
        return True

    def apply_settings(self, preferences, scale):
        self.preferences = preferences
        self.interface_scale = scale
        appearance.apply_theme(self.root, preferences["theme"], scale)
        self._style_menus()
        self.toolbar.recolor()
        self.sidebar.redraw()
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
        if not self.project_notes.flush():
            return False
        if SAVE_PROJECT not in self._active_actions:
            return False
        if not save_as and self.view.project_has_path:
            return self._submit(SAVE_PROJECT)
        path = filedialog.asksaveasfilename(parent=self.root, title=tr("Save project as…"),
                                           defaultextension=".rpff", filetypes=(("Raman", "*.rpff *.scp"),),
                                           confirmoverwrite=False)
        if path:
            if Path(path).exists():
                messagebox.showwarning(tr("Save project"), tr("Choose a new file name."), parent=self.root)
            else:
                return self._submit(SAVE_PROJECT, paths=(path,))
        return False

    def search_library(self, source, text, filters):
        from vibrational_finder.interface_model.reference_browsing import reference_query

        self._search_reference_page(source, reference_query(text, filters))

    def _search_reference_page(self, source, query):
        if self._submit(SEARCH_REFERENCES, reference_source_id=source, reference_query=query):
            self._catalog_job = self._last_job
            self._catalog_search = source, query
            self.more_references.state(["disabled"])

    def _next_reference_page(self):
        if self._catalog is None or not self._catalog.next_cursor or self._catalog_search is None:
            return
        from dataclasses import replace
        from vibrational_finder.interface_model.reference_browsing import reference_query

        source, query = self._catalog_search
        current_source = self.sidebar.sources[self.sidebar.source.current()]
        current = reference_query(self.sidebar.query.get(), self.sidebar.filter.states)
        if source != current_source or replace(query, cursor=None) != current:
            self._search_reference_page(current_source, current)
        else:
            self._search_reference_page(source, replace(query, cursor=self._catalog.next_cursor))

    def _submit_panel(self, action, **kwargs):
        if self._submit(action, **kwargs):
            self.refresh()
            return True
        return False

    def scientific_results(self):
        from .scientific_results import ScientificResultsWindow

        if self._results_window is None or not self._results_window.winfo_exists():
            self._results_window = ScientificResultsWindow(self)
        else:
            self._results_window.lift()

    def edit_measurement(self):
        from .measurement import MeasurementDialog

        view = self.view
        if view is None or view.measurement is None:
            return
        dialog = MeasurementDialog(self.root, view.measurement)
        if dialog.result:
            receipt = self.host.submit(FrontendCommand(
                EDIT_MEASUREMENT, view.revision, parameters=dialog.result, targets=(view.measurement.target,),
            ))
            if receipt.message:
                self.status.set(tr(receipt.message))
            if receipt.status == "accepted":
                self.refresh()

    def export_figure(self):
        from vibrational_finder.plot_export.options import FORMAT_FILTERS, figure_destination
        from vibrational_finder.plot_export.preferences import (
            EXPORT_DEFAULT, read_publication_preferences, save_publication_preferences,
        )
        from vibrational_finder.publication_export_controller import PublicationExportController
        from .plot_export import PlotExportDialog
        from os.path import lexists

        title = tr("Export publication figure")
        try:
            figure = self.plot.capture_figure()
            initial, directory = read_publication_preferences()
            dialog = PlotExportDialog(self.root, figure, initial or EXPORT_DEFAULT)
            if dialog.result is None:
                return
            options = dialog.result
            label, suffixes = FORMAT_FILTERS[options.format]
            path = filedialog.asksaveasfilename(
                parent=self.root, title=title, initialdir=directory,
                initialfile=f"ir_raman_figure{suffixes[0]}", defaultextension=suffixes[0],
                filetypes=((tr(label), tuple(f"*{suffix}" for suffix in suffixes)),), confirmoverwrite=False,
            )
            if not path:
                return
            destination = figure_destination(path, options.format)
            overwrite = lexists(destination)
            if overwrite and not messagebox.askyesno(title, tr("Replace {name}?").format(name=destination.name),
                                                     parent=self.root, default="no"):
                return
            PublicationExportController().export(figure, options, destination, overwrite=overwrite)
        except (ImportError, OSError, RuntimeError, ValueError, MemoryError, tk.TclError) as exc:
            messagebox.showerror(title, tr(str(exc)), parent=self.root)
            return
        try:
            save_publication_preferences(options, destination.parent)
        except OSError:
            pass
        self.status.set(tr("Exported publication figure: {path}").format(path=destination))

    def _move_legend(self, target, x, y, revision):
        if self._submit(MOVE_PLOT_LEGEND, expected=revision, targets=(target,), parameters={"x": x, "y": y}):
            self.refresh()

    def _pick_plot_band(self, target, revision):
        if self._submit(SELECT_BAND, expected=revision, targets=(target,)):
            self.refresh()
            self.band_information_card.show_anchored()
            self.show_tab("processing")
            self.sidebar.processing.open_section("bands")

    def _edit_plot_band(self, action, target, parameters, revision):
        if self._submit(action, expected=revision, targets=(target,), parameters=parameters):
            self.refresh()
            self.show_tab("processing")
            self.sidebar.processing.open_section("bands")
            if action != DELETE_PLOT_BAND:
                self.band_information_card.show_anchored()

    def _plot_legend_menu(self, event):
        workspace = self.view.workspace if self.view else None
        if workspace is None:
            return
        settings = workspace.appearance
        menu = self._legend_menu
        menu.delete(0, "end")
        edit = self.plot.band_menu_at(event.x, event.y)
        if edit is not None and edit[0] in self.active_actions:
            revision = self.view.revision
            menu.add_command(label=tr(PLOT_BAND_ACTIONS[edit[0]].label),
                             command=lambda: self._edit_plot_band(*edit, revision))
            menu.add_separator()
        mode, names = self._legend_mode, self._legend_names
        mode.set(multi_legend_mode(settings))
        names.set(settings.get("legend_visible", True))
        menu.add_checkbutton(label=tr("Spectrum names"), variable=names,
                             command=lambda: self.edit_plot_appearance({"legend_visible": names.get()}))
        phase_names = tk.BooleanVar(menu, value=settings.get("phase_names_visible", True))
        menu.add_checkbutton(label=tr("Phase names"), variable=phase_names,
                             command=lambda: self.edit_plot_appearance({"phase_names_visible": phase_names.get()}))
        if settings.get("label_offsets"):
            menu.add_command(label=tr("Unpin all labels"), command=lambda: self.edit_plot_appearance({"label_offsets": {}}))
        if workspace.stacked:
            phases = self._phase_legend_menu
            phases.delete(0, "end")
            for key, label in PLOT_CONTROLS.phase_legend_modes:
                phases.add_radiobutton(label=tr(label), value=key, variable=mode,
                                      command=lambda: self.edit_plot_appearance({"multi_phase_legend_mode": mode.get()}))
            menu.add_cascade(label=tr("Phase legend"), menu=phases)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    def _redraw_plot(self):
        if not self.view:
            return
        visible = self.view.layers
        if self.view.band_plot.preview:
            visible = tuple(layer for layer in visible if layer.id != BAND_PREVIEW_LAYER)
        editor = self.view.phase_editor
        fitted = editor and editor.fitted and not self.view.processing_preview and not self.view.background_preview
        experiment = not fitted or any(t.field == "experiment" and t.checked for t in editor.traces)
        workspace = self.view.workspace
        self.plot.set_appearance(self._plot_appearance, wavelength=workspace.wavelength if workspace else None,
                                 kind=workspace.kind if workspace else "raman")
        pending = self.view.processing_preview
        if pending and pending.section == CALIBRATION_SECTION:
            if self._calibration_view is None:
                self._calibration_view = (self.view.active_spectrum, self.view.context.spectrum, self.plot.view_range)
            if self.view.measurement:
                self.plot.set_title(self.view.measurement.name)
            self.plot.set_spectrum(self.view.context.spectrum, layers=visible, axis_preview=True)
            return
        previous, self._calibration_view = self._calibration_view, None
        preview_range = self.plot.view_range if previous else None
        if workspace is None:
            self.plot.set_spectrum(self.view.context.spectrum, visible, experiment=experiment)
            return
        primary = workspace.traces[0] if workspace.traces else None
        is_active = primary and self.view.active_spectrum and primary.id == self.view.active_spectrum.id
        self.plot.set_title(primary.name if primary else "")
        self.plot.set_spectrum(primary.spectrum if primary else None,
                               visible if is_active or self.view.active_spectrum is None else (),
                               experiment=experiment if is_active else True, workspace=workspace,
                               original=self.view.context.spectrum if is_active else None)
        if previous and previous[:2] == (self.view.active_spectrum, self.view.context.spectrum):
            self.plot.restore_view(previous[2])
        elif previous and previous[0] == self.view.active_spectrum and workspace.mode == "One":
            self.plot.restore_view(preview_range)

    def phase_search(self, action):
        self.map_tabs.spectrum_view()
        if self._submit(action, reference_query=self._phase_query(self.sidebar.query.get())):
            self._catalog = None

    def _stop_gain(self):
        if self._submit(STOP_GAIN):
            self._catalog = None
            self.refresh()

    def cancel_phase_search(self):
        if self.view.jobs:
            self._submit(CANCEL_PHASE_SEARCH, targets=(self.view.jobs[-1].target,))

    def phase_search_settings(self):
        from .phase_search import PhaseSearchDialog

        options = self.view.phase_search_options
        if options is not None:
            dialog = PhaseSearchDialog(self.root, options)
            if dialog.result is not None and self._submit(SET_PHASE_SEARCH_OPTIONS, parameters=dialog.result):
                self.refresh()

    def _phase_query(self, text):
        filters = self.sidebar._states
        return ReferenceSearchRequest(text=text,
            required_elements={k for k, v in filters.items() if v == "required"},
            excluded_elements={k for k, v in filters.items() if v == "excluded"})

    def plugin_match(self):
        if self._submit(LIST_MATCH_METHODS):
            self._match_catalog_job = self._last_job
            self.refresh()

    def _choose_plugin_match(self, view):
        from vibrational_finder.interface_model.method_editor import method_choices

        if self.view.revision != view.revision:
            return
        choices = dict(method_choices(view.match_methods))
        dialog = _MatchPicker(self.root, choices, self.sidebar.query.get())
        if dialog.result and self.view.revision == view.revision:
            method, text = dialog.result
            self._submit_panel(Command.PLUGIN_MATCH, analysis_method=method, reference_query=self._phase_query(text))

    def _accept_state(self):
        selected = self.candidates.selection()
        row = self._rows.get(selected[0]) if selected else None
        enabled = ACCEPT_PHASE in self._active_actions and selected and (
            selected[0] in self._cards or (row and row.target))
        self.accept_button.state(["!disabled" if enabled else "disabled"])

    def _accept_candidate(self, event=None):
        selected = self.candidates.selection()
        if event is not None and (not selected or self.candidates.identify_row(event.y) != selected[0]):
            return
        row = self._rows.get(selected[0]) if selected else None
        if selected and (card := self._cards.get(selected[0])):
            if self._submit(ACCEPT_PHASE, reference_fetch=ReferenceFetchRequest(card.key, card.revision)):
                self.refresh()
        elif row and row.target and self._submit(ACCEPT_PHASE, targets=(row.target,)):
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
        results = tuple(result for result in self._preview_cards.values() if result and result.card)
        cards = tuple(result.card for result in results)
        self.plot.set_reference_cards(cards)
        self.sidebar.show_card(cards[-1] if cards else None, results[-1].warnings if results else ())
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
        if job and job.status not in {"queued", "running"}:
            if job.target == self._catalog_job:
                self._catalog_job = None
                if job.status == "finished":
                    self._catalog = view.reference_search
        if (job and self._fetch_job and job.target == self._fetch_job[0]
                and job.status not in {"queued", "running"}):
            _, iid = self._fetch_job
            self._fetch_job = None
            if self._catalog is view.reference_search and iid in self._cards:
                result = view.reference_card if job.status == "finished" else None
                card = result.card if result is not None else None
                self._preview_cards[iid] = result if card and card.key == self._cards[iid].key else None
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
        if self._catalog is not None:
            self.result_count.configure(text=f"{tr('References')}: {n}")
        else:
            accepted = any(item.id == ACCEPTED.id and item.rows for item in view.tables)
            label = "Gain" if accepted else table.columns[4] if table and len(table.columns) > 4 else "Match"
            if accepted and RUN_GAIN in self._active_actions and STOP_GAIN not in self._active_actions:
                label = "Manual selection"
            self.result_count.configure(text=f"{count}  {tr(label)}")
        if STOP_GAIN in self._active_actions:
            self.stop_gain_button.pack(side="right", padx=2, before=self.result_count)
        else:
            self.stop_gain_button.pack_forget()
        if CANCEL_PHASE_SEARCH in self._active_actions:
            self.cancel_phase_button.pack(side="right", padx=2, before=self.result_count)
        else:
            self.cancel_phase_button.pack_forget()
        if self._catalog is not None and self._catalog.next_cursor:
            self.more_references.pack(side="right", padx=2, before=self.result_count)
            self.more_references.state(["!disabled" if SEARCH_REFERENCES in self._active_actions else "disabled"])
        else:
            self.more_references.pack_forget()
        for button in (self.accept_button, self.next_button):
            if n and ((self._catalog is None and table and table.id == CANDIDATES.id)
                      or (self._catalog is not None and button is self.accept_button
                          and ACCEPT_PHASE in self._active_actions)):
                button.pack(side="right", padx=2)
            else:
                button.pack_forget()
        if current is self._rendered_candidates:
            return
        self.score_tips.hide()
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
                    card.source_name or card.key.source_id, card.formula or "", card.name or "",
                    f"{card.laser_nm:g}" if card.laser_nm is not None else "—", "—", "—"))
                self._cards[iid] = card
            status = f"{tr('References')}: {len(rows)}"
            if self._catalog.warnings:
                status += " · " + tr("unavailable: {names}").format(names=", ".join(self._catalog.warnings))
            self.status.set(status)
        elif table is not None:
            if table.id == CANDIDATES.id:
                heading_text(self.candidates, self.candidates["columns"][4], table.columns[4])
            for row in table.rows:
                source, formula, compound, laser, score, gain = row.cells
                iid = self.candidates.insert("", "end", values=(
                    source, formula, compound, f"{laser:g}" if laser is not None else "—",
                    f"{score:.1f}" if score is not None else tr("Inactive"), gain or "—",
                ))
                if table.id == CANDIDATES.id or row.evidence is not None:
                    self._rows[iid] = row

    def band_search(self):
        if self._submit(RUN_BAND_SEARCH):
            self._catalog = None

    def _submit(self, action: str, *, paths=(), targets=(), expected=None, **kwargs) -> bool:
        if self.view is None or action not in self._active_actions:
            return False
        revision = self.view.revision if expected is None else expected
        result = self.host.submit(FrontendCommand(action, revision, targets=targets, selected_paths=paths, **kwargs))
        self._last_job = getattr(result, "job", None)
        if result.message:
            self.status.set(tr(result.message))
        return result.status == "accepted"

    def _select_tree_row(self, iid):
        if self.tree.selection() != (iid,):
            token = self._tree_programmatic = object()
            self.tree.selection_set(iid)
            self.root.after_idle(lambda: self._end_tree_selection(token))
        self.tree.focus(iid)

    def _end_tree_selection(self, token):
        if token is self._tree_programmatic:
            self._tree_programmatic = None

    def _sync_selection(self):
        active = self.view.active_spectrum
        current = self.tree.focus()
        if active != self._selection or not current or not self.tree.exists(current):
            iid = next((key for key, target in self._targets.items() if target == active), "project")
            self._select_tree_row(iid)
        self._selection = active

    def _tree_selected(self, _event) -> None:
        self.project_notes.sync()
        items = self.tree.selection()
        if self._tree_programmatic is not None or not items:
            return
        ref = self._targets.get(items[0])
        if ref is not None:
            self.map_tabs.spectrum_view()
        if ref is not None and ref != self._selection:
            if self._submit(SELECT, targets=(ref,)):
                self.refresh()
            else:
                self._sync_selection()

    def raman_maps(self, index=None):
        from .map_dialog import MapDialog

        if self.view.map_count:
            self.map_tabs.show_map(index)
            return
        try:
            editor = self.host.begin_map_workspace(self.view.revision)
        except ValueError as exc:
            self.status.set(tr(str(exc)))
            return
        try:
            window = MapDialog(self.root, editor)
            self.root.wait_window(window)
        finally:
            editor.close()
        self.refresh()
        if window.added=="identify":
            self.phase_search(Command.IDENTIFY)
        elif self.view.map_count and not window.added:
            self.map_tabs.show_map()

    def open_project_version(self):
        self.open_project(history=True)

    def open_project(self, *, history=False) -> None:
        if not self.project_notes.flush():
            return False
        if OPEN in self._active_actions:
            path = filedialog.askopenfilename(parent=self.root, title=tr("Open project version…" if history else "Open Raman project"),
                                               filetypes=((tr("Raman project"), "*.rpff *.scp"),))
            parameters = {}
            if path and history:
                from vibrational_finder.io import project_history
                try:
                    versions = project_history(path)
                    labels = [v.label for v in versions]
                except (ValueError, OSError) as exc:
                    messagebox.showwarning(tr("Project history"), tr(str(exc)), parent=self.root)
                    return
                if not labels:
                    return
                index = _VersionPicker(self.root, labels).result
                if index is None:
                    return
                if index:
                    parameters["revision"] = versions[index].number
            if path and self._submit(OPEN, paths=(path,), parameters=parameters):
                self._selection = None
                self.plot.set_title("")

    def manage_instruments(self):
        self.settings()
        self._settings.search.set("")
        self._settings.show_page("instruments")

    def import_spectrum(self) -> None:
        if IMPORT in self._active_actions:
            from vibrational_finder.io.xy_loader import supported_spectrum_extensions
            patterns = " ".join(f"*{suffix}" for suffix in supported_spectrum_extensions())
            paths = filedialog.askopenfilenames(parent=self.root, title=tr("Import Raman spectra"),
                                                filetypes=((tr("Raman data"), patterns),
                                                           ("CSV / Excel", "*.csv *.xlsx"),
                                                           (tr("All files"), "*")))
            if paths:
                self._import_paths(IMPORT, paths)

    def import_folder(self):
        folder = filedialog.askdirectory(parent=self.root, title=tr("Import folder as spectra"), mustexist=True)
        if folder:
            self._import_paths(Command.IMPORT_FOLDER, (folder,))

    def _import_paths(self, action, paths):
        from .instruments import instrument_dialog

        metadata = instrument_dialog(self.root, importing=True)
        if metadata is not None and self._submit_panel(action, paths=paths, parameters=metadata):
            self._selection = None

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
        if not self.project_notes.flush():
            return False
        self.refresh()
        needs_save = self.view and (self.view.project_modified or self.view.needs_save_on_close)
        if needs_save and SAVE_PROJECT not in self._active_actions:
            self.status.set(tr("Wait for the current project operation to finish."))
            return

        def revision():
            self.refresh()
            return self.view.revision

        def save():
            if not self.save_project():
                return False
            self._close_after_save = self._last_job
            return self._close_after_save is not None

        if self._project_close.request(needs_save=needs_save, revision=revision, save=save,
                ask=lambda title, question: messagebox.askyesnocancel(
                    tr(title), tr(question), parent=self.root, default="yes")):
            self._finish_close()

    def _finish_close(self):
        self.map_tabs.reset()
        if self._poll_id is not None:
            self.root.after_cancel(self._poll_id)
            self._poll_id = None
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
            root.deiconify()
            root.update_idletasks()
            host.mark_ready()
            desktop.start_polling()
            if not smoke_test:
                from vibrational_finder.interface_model.learning import WELCOME, demo_mode
                if demo_mode():
                    root.after(350, lambda: desktop.show_help("learn"))
                else:
                    from .learning_help import offer_databases
                    desktop.update_controller().schedule()
                    root.after(400, lambda: offer_databases(desktop))
                    root.after(900, lambda: desktop.status.set(tr(WELCOME)) if not desktop.view.active_spectrum else None)
                root.mainloop()
        finally:
            try:
                root.destroy()
            except tk.TclError:
                pass
        return 0


provider = TkinterProvider()
