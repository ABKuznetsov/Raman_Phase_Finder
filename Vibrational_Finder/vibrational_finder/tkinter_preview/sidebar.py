"""Tk controls for local reference browsing and host background commands."""
import tkinter as tk
from tkinter import ttk

from vibrational_finder.tkinter_preview.language import caption, choices, heading, watch
from vibrational_finder.interface_model.commands import Command
from vibrational_finder.interface_model.elements import ElementFilter, actinides, lanthanides, periodic_table_positions
from vibrational_finder.interface_model.phases import ACCEPTED, PHASE_ACTIONS
from vibrational_finder.interface_model.language import tr
from vibrational_finder.plugin_api.frontend import (
    DECONVOLVE, REMOVE_PHASE, SEARCH_REFERENCES, BACKGROUND_APPLY, BACKGROUND_PREVIEW, BACKGROUND_UNDO,
)

def _label(parent, text, *, title=False):
    label = ttk.Label(parent, style="Title.TLabel" if title else "TLabel",
                             anchor="w", justify="left", wraplength=295)
    return caption(label, text) if text else label


class AnalysisSidebar(ttk.Frame):
    """Use the host's local, read-only catalog separately from scored searches."""

    sources = ("user", "project", "rruff", "rod")

    def __init__(self, parent, *, presentation, search, preview, apply, undo, setup, scientific, submit, redraw_plot):
        super().__init__(parent)
        self._submit = submit
        self._accepted = None
        self._targets = {}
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
        self.sections = {}
        self.scientific = scientific
        if not scientific:
            _label(processing, "For Match, Gain, deconvolution and arPLS, select SciPy in Settings.").pack(fill="x", pady=6)
        for spec in presentation.spec.processing_sections:
            if spec.key == "background":
                panel = self.sections[spec.key] = caption(ttk.LabelFrame(processing, padding=4), spec.title_key)
                panel.pack(fill="x", pady=3)
                self._background(panel, preview, apply, undo)
            elif spec.key == "phase_deconvolution":
                self.fit = self.sections[spec.key] = ttk.Button(processing, text=spec.title,
                                                               command=lambda: submit(DECONVOLVE))
                caption(self.fit, spec.title_key).pack(fill="x", pady=3)
                self.layers = {}
                options = ttk.Frame(processing)
                options.pack(fill="x")
                for i, (key, label, default) in enumerate(presentation.spec.phase_display.controls()):
                    flag = tk.BooleanVar(self, default)
                    self.layers[key] = flag
                    toggle = caption(ttk.Checkbutton(options, variable=flag, command=redraw_plot), label)
                    toggle.grid(row=i // 2, column=i % 2, sticky="w")
            else:
                button = self.sections[spec.key] = caption(ttk.Button(processing, state="disabled"), spec.title_key)
                button.pack(fill="x", pady=2)
        caption(ttk.Button(processing, command=setup), "Settings…").pack(fill="x", pady=4)
        self.info = _label(details, "", title=True)
        self.info.pack(fill="x", pady=(0, 10))
        self.details = _label(details, "")
        self.details.pack(fill="x")
        self._card = None
        self._card_text = ""
        self._has_spectrum = False
        watch(self, "sidebar", lambda bar: bar._language_changed(), initial=False)

    def _language_changed(self):
        self.redraw()
        if not self._has_spectrum:
            self.info.configure(text=tr("No active spectrum"))
        if self.details.cget("text") == self._card_text:
            self.show_card(self._card)

    def _background(self, processing, preview, apply, undo):
        ttk.Label(processing, text="arPLS  ·  log₁₀ λ").pack(anchor="w", pady=6)
        self.power = ttk.Combobox(processing, state="readonly", values=[tr("Auto"), *range(2, 11)])
        self.power.current(0)
        choices(self.power, ("Auto", *map(str, range(2, 11))))
        self.power.pack(fill="x")
        self.preview = ttk.Button(processing, text=tr("Preview"), command=lambda: preview(
            {} if not self.power.current() else {"log10_lambda": int(self.power.get())}))
        caption(self.preview, "Preview")
        self.apply = caption(ttk.Button(processing, command=apply), "Apply preview")
        self.undo = caption(ttk.Button(processing, command=undo), "Undo background")
        for button in (self.preview, self.apply, self.undo):
            button.pack(fill="x", pady=(3, 0))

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
        choices(source, ("User Library", "Project", "RRUFF", "ROD"))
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
        caption(ttk.Button(buttons, style="Emphasis.TButton", command=self.clear_filters),
                "Clear search").grid(row=0, column=1, sticky="ew", padx=(2, 0))
        self.redraw()

        _label(page, self._table.label_key, title=True).pack(fill="x", pady=(6, 2))
        columns = tuple(c.label_key for c in self._table.columns)
        self.accepted = ttk.Treeview(page, columns=columns, show="headings", height=3, selectmode="browse")
        for i, (name, width) in enumerate(zip(columns, (72, 152, 64))):
            heading(self.accepted, name, name)
            self.accepted.column(name, width=width, minwidth=32, stretch=i == 1)
        self.remove = caption(ttk.Button(page, command=self._remove), PHASE_ACTIONS[REMOVE_PHASE].label)
        self.accepted.pack(fill="both", expand=True)
        self.accepted.bind("<<TreeviewSelect>>", lambda _: self._set_remove())
        self.accepted.bind("<Delete>", lambda _: self.remove.invoke())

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
        if self._targets and not self.remove.winfo_manager():
            self.remove.pack(side="bottom", fill="x", before=self.accepted, pady=3)
        elif not self._targets:
            self.remove.pack_forget()
        self.remove.state(["!disabled" if self._can_remove and self.accepted.selection() else "disabled"])

    def _remove(self):
        selected = self.accepted.selection()
        if selected and selected[0] in self._targets:
            self._submit(REMOVE_PHASE, targets=(self._targets[selected[0]],))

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
        table = next((t for t in view.tables if t.id == ACCEPTED.id), None)
        if table is not self._accepted:
            self._accepted = table
            self._targets.clear()
            self.accepted.delete(*self.accepted.get_children())
            for row in table.rows if table else ():
                color, name, score = row.cells
                iid = self.accepted.insert("", "end", values=(color, name, f"{score:.1f}"))
                self._targets[iid] = row.target
        self._can_remove = REMOVE_PHASE in actions
        self._set_remove()
        for button, enabled in (
            (self.fit, DECONVOLVE in actions),
            (self.find, SEARCH_REFERENCES in actions),
            (self.preview, self.scientific and BACKGROUND_PREVIEW in actions),
            (self.apply, BACKGROUND_APPLY in actions),
            (self.undo, BACKGROUND_UNDO in actions),
        ):
            button.state(["!disabled" if enabled else "disabled"])
        spectrum = view.context.spectrum
        self._has_spectrum = bool(spectrum and spectrum.x)
        self.info.configure(text=(f"{len(spectrum.x)} · {min(spectrum.x):g} – {max(spectrum.x):g} {spectrum.x_unit}"
                                  if spectrum and spectrum.x else tr("No active spectrum")))

    def show_card(self, card):
        self._card = card
        if not card:
            self._card_text = tr("Choose a reference to see its lines.")
        else:
            positions = ", ".join(f"{line.band.position:g}" for line in card.bands)
            self._card_text = "\n\n".join(filter(None, (
                card.name, card.formula, f"{positions} cm⁻¹" if positions else tr("No reference lines"),
                card.citation, card.doi,
            )))
        self.details.configure(text=self._card_text)
