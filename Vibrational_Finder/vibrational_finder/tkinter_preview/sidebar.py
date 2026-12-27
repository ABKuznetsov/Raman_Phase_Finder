"""Tk controls for references, shared processing panels and phase details."""
import tkinter as tk
from tkinter import colorchooser, ttk

from vibrational_finder.tkinter_preview.language import caption, choices, heading, watch
from vibrational_finder.interface_model.commands import Command
from vibrational_finder.interface_model.elements import ElementFilter, actinides, lanthanides, periodic_table_positions
from vibrational_finder.interface_model.phases import ACCEPTED, PHASE_ACTIONS
from vibrational_finder.interface_model.language import tr
from vibrational_finder.interface_model.measurement import MEASUREMENT_ACTION
from vibrational_finder.interface_model.reference_browsing import (
    ENABLED_REFERENCE_SOURCES, ENABLED_REFERENCE_SOURCES_LABEL, reference_card_text,
)
from vibrational_finder.plugin_api.frontend import (
    CLEAR_RESULTS, EDIT_MEASUREMENT, EXPORT_ACCEPTED_REFERENCES, REMOVE_PHASE, RESULT_COLOR, SEARCH_REFERENCES,
    SET_RESULT_VISIBLE,
)

from .processing import ProcessingPane


def _label(parent, text, *, title=False):
    label = ttk.Label(parent, style="Title.TLabel" if title else "TLabel",
                             anchor="w", justify="left", wraplength=295)
    return caption(label, text) if text else label


class AnalysisSidebar(ttk.Frame):
    """Use the host's local, read-only catalog separately from scored searches."""

    sources = (ENABLED_REFERENCE_SOURCES, "user", "project", "rruff", "rod")

    def __init__(self, parent, *, presentation, search, setup, submit, export_plot, edit_measurement, export_references):
        super().__init__(parent)
        self._submit = submit
        self._accepted = None
        self._phase_rows = {}
        self._phase_colors = {}
        self._phase_view = None
        self._phase_actions = set()
        self._export_references = export_references
        self.tabs = tabs = ttk.Notebook(self)
        tabs.pack(fill="both", expand=True)
        self.pages = pages = {}
        for spec in presentation.tabs:
            pages[spec.id] = page = ttk.Frame(tabs, padding=3)
            tabs.add(page, text=spec.label)
            watch(page, "tab", lambda p, tab=spec: p.master.tab(p, text=tab.label))
        elements, processing, details = pages["elements"], pages["processing"], pages["details"]
        self._table = presentation.tables[ACCEPTED.id]
        self.filter = ElementFilter({}, [], False)
        self._search = search
        self._elements_page(elements)
        self.processing = ProcessingPane(processing, presentation.spec, submit, export_plot, setup)
        self.processing.pack(fill="both", expand=True)
        self.info = _label(details, "", title=True)
        self.info.pack(fill="x", pady=(0, 10))
        self.measurement = caption(ttk.Button(details, command=edit_measurement), MEASUREMENT_ACTION.label)
        self.measurement.pack(fill="x", pady=(0, 8))
        self.details = _label(details, "")
        self.details.pack(fill="x")
        self._card = None
        self._card_warnings = ()
        self._card_text = ""
        self._has_spectrum = False
        watch(self, "sidebar", lambda bar: bar._language_changed(), initial=False)

    def destroy(self):
        self._phase_colors.clear()
        super().destroy()

    def _language_changed(self):
        self.redraw()
        if not self._has_spectrum:
            self.info.configure(text=tr("No active spectrum"))
        if self.details.cget("text") == self._card_text:
            self.show_card(self._card, self._card_warnings)

    def _elements_page(self, page):
        table = ttk.Frame(page, style="Frame.TFrame", padding=5)
        table.pack(fill="x")
        _label(table, "Element filters", title=True).pack(fill="x")
        self.canvas = tk.Canvas(table, width=260, height=211, highlightthickness=0, borderwidth=0)
        self.canvas.pack(fill="x", pady=(2, 0))
        self.canvas.bind("<Configure>", self.redraw)
        self.canvas.bind("<Button-1>", self._click)
        self.canvas.bind("<Button-3>", lambda event: self._click(event, exclude=True))
        self.exclude = caption(ttk.Button(self.canvas, command=self.toggle_others, style="Elements.TButton"),
                               "Exclude others")
        legend = ttk.Frame(table)
        legend.pack(fill="x")
        for label, color in (("Required", "#2768af"), ("Optional", "#078578"), ("Excluded", "#a71661")):
            ttk.Label(legend, text=" H ", style="Legend.TLabel", background=color, foreground="white").pack(
                side="left", padx=(0, 3))
            caption(ttk.Label(legend, style="Legend.TLabel"), label).pack(side="left", padx=(0, 8))
        page.bind("<Configure>", self._fit_elements)
        filters = ttk.Frame(page, style="Frame.TFrame", padding=5)
        filters.pack(fill="x", pady=(6, 0))
        self.legend = ttk.Label(filters, anchor="w", width=1)
        self.legend.pack(fill="x")
        fields = ttk.Frame(filters)
        fields.pack(fill="x", pady=4)
        self.source = source = ttk.Combobox(fields, state="readonly", width=12)
        choices(source, (ENABLED_REFERENCE_SOURCES_LABEL, "User Library", "Project", "RRUFF", "ROD"))
        source.current(0)
        source.pack(side="right", padx=(4, 0))
        self.query = query = ttk.Entry(fields, width=12)
        query.pack(side="left", fill="x", expand=True)
        self.placeholder = caption(ttk.Label(query, style="Muted.TLabel", cursor="xterm"), "Name, mineral or formula")
        self.placeholder.bind("<Button-1>", lambda _: query.focus_set())
        query.bind("<FocusIn>", lambda _: self.placeholder.place_forget())
        query.bind("<FocusOut>", lambda _: self._placeholder())
        self._placeholder()
        buttons = ttk.Frame(filters)
        buttons.pack(fill="x")
        buttons.columnconfigure((0, 1), weight=1, uniform="search")
        self.find = caption(ttk.Button(buttons, style="Emphasis.TButton",
                            command=lambda: self._search(self.sources[source.current()], query.get(), self._states)),
                            "Search database")
        self.find.grid(row=0, column=0, sticky="ew", padx=(0, 2))
        query.bind("<Return>", lambda _: self.find.invoke())
        self.clear = caption(ttk.Button(buttons, style="Emphasis.TButton", command=self.clear_filters),
                             "Clear search")
        self.clear.grid(row=0, column=1, sticky="ew", padx=(2, 0))
        self.redraw()

        self.accepted_title = _label(page, self._table.label_key, title=True)
        self.accepted_title.pack(fill="x", pady=(6, 2))
        columns = tuple(c.label_key for c in self._table.columns)
        self.accepted = ttk.Treeview(page, columns=columns[1:], show="tree headings", height=3, selectmode="extended")
        for column, label, width in zip(("#0", *columns[1:]), columns, (54, 152, 64), strict=True):
            heading(self.accepted, column, label)
            self.accepted.column(column, width=width, minwidth=32, stretch=label == "Compound")
        self.accepted_menu = tk.Menu(self.accepted, tearoff=False)
        self.remove = caption(ttk.Button(page, command=self._remove), PHASE_ACTIONS[REMOVE_PHASE].label)
        self.accepted.pack(fill="both", expand=True)
        from .score_tips import ScoreTips
        self.score_tips = ScoreTips(self.accepted, self._phase_rows)
        self.accepted.bind("<<TreeviewSelect>>", lambda _: self._set_remove())
        self.accepted.bind("<Delete>", lambda _: self.remove.invoke())
        self.accepted.bind("<Double-Button-1>", self._edit_color_cell)
        self.accepted.bind("<Button-3>", self._show_accepted_menu)
        if self.tk.call("tk", "windowingsystem") == "aqua":
            self.accepted.bind("<Control-Button-1>", self._show_accepted_menu)

    def _fit_elements(self, event):
        height = max(135, min(211, event.height - 310))
        if height != int(self.canvas.cget("height")):
            self.canvas.configure(height=height)
        style = ttk.Style(self)
        font = self.tk.splitlist(style.lookup(".", "font"))
        size = min(abs(int(font[1])), max(10, event.width // 26))
        style.configure("Legend.TLabel", font=(font[0], -size))
        style.configure("TNotebook.Tab", font=(font[0], -size), padding=(6 if event.width < 345 else 10, 7))
        style.configure("Elements.TButton", font=(font[0], -min(size, 13)), padding=(2, 1))

    def _set_remove(self):
        if self._phase_rows and not self.remove.winfo_manager():
            self.remove.pack(side="bottom", fill="x", before=self.accepted, pady=3)
        elif not self._phase_rows:
            self.remove.pack_forget()
        self.remove.state(["!disabled" if REMOVE_PHASE in self._phase_actions and self.accepted.selection() else "disabled"])

    def _remove(self):
        selected = self.accepted.selection()
        if selected and (row := self._phase_rows.get(selected[0])) is not None:
            self._submit(REMOVE_PHASE, targets=(row.target,), expected=self._phase_view.revision)

    def _edit_color_cell(self, event):
        if self.accepted.identify_column(event.x) == "#0":
            row = self._phase_rows.get(self.accepted.identify_row(event.y))
            if row:
                self._choose_phase_color(row, self._phase_view)

    def _choose_phase_color(self, row, view):
        if RESULT_COLOR not in self._phase_actions:
            return
        initial = row.cells[0]
        try:
            self.winfo_rgb(initial)
        except tk.TclError:
            initial = "#1a73e8"
        _, color = colorchooser.askcolor(initialcolor=initial, parent=self, title=tr("Select reference color"))
        if color:
            self._submit(RESULT_COLOR, targets=(row.target,), parameters={"color": color}, expected=view.revision)

    def _show_accepted_menu(self, event):
        if not self._phase_rows:
            return
        view = self._phase_view
        menu = self.accepted_menu
        menu.delete(0, "end")
        iid = self.accepted.identify_row(event.y)
        selected = self.accepted.selection()
        row = self._phase_rows.get(iid)
        if row:
            if iid not in selected:
                self.accepted.selection_set(iid)
                self.accepted.focus(iid)
                selected = (iid,)
            target = (row.target,)
            if SET_RESULT_VISIBLE in self._phase_actions:
                menu.add_command(label=tr("Hide from plot" if row.visible else "Show on plot"),
                                 command=lambda: self._submit(SET_RESULT_VISIBLE, targets=target,
                                                              parameters={"visible": not row.visible}, expected=view.revision))
            if RESULT_COLOR in self._phase_actions:
                menu.add_command(label=tr("Change color…"), command=lambda: self._choose_phase_color(row, view))
        if selected and EXPORT_ACCEPTED_REFERENCES in self._phase_actions:
            targets = tuple(self._phase_rows[key].target for key in selected)
            menu.add_command(label=tr("Export selected references…"), command=lambda: self._export_references(view, targets))
        if row and REMOVE_PHASE in self._phase_actions:
            menu.add_command(label=tr("Remove result"), command=lambda: self._submit(
                REMOVE_PHASE, targets=(row.target,), expected=view.revision))
        if CLEAR_RESULTS in self._phase_actions:
            menu.add_command(label=tr("Clear {name}").format(name=self.accepted_title.cget("text").lower()),
                             command=lambda: self._submit(CLEAR_RESULTS, expected=view.revision))
        if menu.index("end") is not None:
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()
        return "break"

    def _render_accepted(self, table):
        tree = self.accepted
        selected, focused = tree.selection(), tree.focus()
        self.score_tips.hide()
        self._phase_rows.clear()
        tree.delete(*tree.get_children())
        self._phase_colors.clear()
        self.accepted_title.configure(text=tr(table.title) if table else self._table.label)
        for row in table.rows if table else ():
            color, name, score = row.cells
            if row.selection_origin:
                name = f"{name} · {tr(row.selection_origin)}"
            image = tk.PhotoImage(master=tree, width=16, height=12)
            try:
                image.put(color, to=(0, 0, 16, 12))
            except tk.TclError:
                image.put("#1a73e8", to=(0, 0, 16, 12))
            self._phase_colors[row.target.id] = image
            if row.visible is False:
                name = f"{name} {tr('(hidden on plot)')}"
            iid = tree.insert("", "end", iid=row.target.id, image=image,
                              values=(name, f"{score:.1f}" if score is not None else "—"))
            self._phase_rows[iid] = row
        picked = tuple(key for key in selected if key in self._phase_rows)
        if picked:
            tree.selection_set(*picked)
        if focused in self._phase_rows:
            tree.focus(focused)

    @property
    def _states(self):
        return self.filter.states

    def _placeholder(self):
        if not self.query.get() and self.focus_get() != self.query:
            self.placeholder.place(x=6, rely=.5, anchor="w", relwidth=.94)
        else:
            self.placeholder.place_forget()

    def clear_filters(self):
        self.filter.change(Command.CLEAR_SEARCH, None)
        self.query.delete(0, "end")
        self._placeholder()
        self.redraw()

    def toggle_others(self):
        self.filter.change(Command.TOGGLE_EXCLUSIONS, None)
        self.redraw()

    def _click(self, event, exclude=False):
        tags = self.canvas.gettags("current")
        if not tags or not tags[0].startswith("element:"):
            return
        symbol = tags[0].split(":")[1]
        self.filter.change(Command.EXCLUDE_ELEMENT if exclude else Command.REQUIRE_ELEMENT, symbol)
        self.redraw()

    def redraw(self, _event=None):
        canvas = self.canvas
        style = ttk.Style(self)
        canvas.configure(background=style.lookup(".", "background"))
        width, height = canvas.winfo_width(), canvas.winfo_height()
        muted = style.lookup("Muted.TLabel", "foreground")
        filters = "  ".join(("+" if state == "required" else "−") + element
                            for element, state in self._states.items()
                            if state == "required" or not self.filter.exclude_others)
        if self.filter.exclude_others:
            filters = (filters + " · " if filters else "") + tr("Exclude others")
        self.legend.configure(text=tr("Chemical filter: {filters}").replace("{filters}", filters)
                              if filters else tr("Chemical filter: none"))
        self.exclude.state(["selected" if self.filter.exclude_others else "!selected"])
        canvas.delete("all")
        cell_width, cell_height = width / 19, height / 10.65
        size = -max(7, min(12, int(cell_width * 0.55), int(cell_height * .8)))
        canvas.create_window(7.7 * cell_width, 3 * cell_height, window=self.exclude,
                             width=min(155, int(8.8 * cell_width)), height=29)

        def place(label: str, row: float, column: int, *, element: bool = False) -> None:
            x, y = column * cell_width, row * cell_height
            tags = ("element:" + label,) if element else ()
            if element:
                color = {"required": "#2768af", "excluded": "#a71661"}.get(self._states.get(label), "#078578")
                canvas.create_rectangle(x + 1, y + 1, x + cell_width - 1, y + cell_height - 1,
                                        fill=color, outline=color, tags=tags)
            canvas.create_text(x + cell_width / 2, y + cell_height / 2, text=label,
                               font=("TkDefaultFont", size, "bold" if element else "normal"),
                               fill="#ffffff" if element else muted, tags=tags)

        for group in range(1, 19):
            place(str(group), 0, group)
        for period in range(1, 8):
            place("P" + str(period), period, 0)
        for symbol, period, group in periodic_table_positions():
            place(symbol, period, group, element=True)
        for index, row in enumerate((lanthanides(), actinides())):
            place(("L", "A")[index], 8.55 + index, 3)
            for group, symbol in enumerate(row, 4):
                place(symbol, 8.55 + index, group, element=True)

    def set_view(self, view):
        actions = {a.id for a in view.actions}
        if view.reference_sources:
            entries = ((ENABLED_REFERENCE_SOURCES, ENABLED_REFERENCE_SOURCES_LABEL),
                       *((item.id, item.name) for item in view.reference_sources))
            if entries != getattr(self, "_source_entries", ()):
                index = self.source.current()
                previous = self.sources[index] if 0 <= index < len(self.sources) else ENABLED_REFERENCE_SOURCES
                self._source_entries = entries
                self.sources = tuple(key for key, _ in entries)
                choices(self.source, tuple(name for _, name in entries))
                self.source.current(self.sources.index(previous) if previous in self.sources else 0)
        table = next((t for t in view.tables if t.id == ACCEPTED.id), None)
        if table != self._accepted or (self._phase_view and self._phase_view.active_spectrum != view.active_spectrum):
            self._accepted = table
            self._render_accepted(table)
        self._phase_view, self._phase_actions = view, actions
        self._set_remove()
        self.processing.set_view(view)
        self.measurement.state(["!disabled" if EDIT_MEASUREMENT in actions else "disabled"])
        self.find.state(["!disabled" if SEARCH_REFERENCES in actions else "disabled"])
        spectrum = view.context.spectrum
        self._has_spectrum = bool(spectrum and spectrum.x)
        self.info.configure(text=(f"{len(spectrum.x)} · {min(spectrum.x):g} – {max(spectrum.x):g} {spectrum.x_unit}"
                                  if spectrum and spectrum.x else tr("No active spectrum")))

    def show_card(self, card, warnings=()):
        self._card = card
        self._card_warnings = warnings
        self._card_text = reference_card_text(card, warnings)
        self.details.configure(text=self._card_text)
