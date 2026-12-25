"""Native Tk controls for the shared program settings contract."""
import tkinter as tk
from tkinter import colorchooser, messagebox, ttk

from vibrational_finder.apps.interface_settings import (
    MIN_SCALE, MAX_SCALE, SCALE_LABELS, Scale,
)
from vibrational_finder.interface_model.language import tr
from vibrational_finder.instruments import LASERS
from vibrational_finder.apps.program_settings import ProgramSettings, Access, ERRORS, storage, shortcuts, ACTIONS
from . import appearance
from .language import caption, watch


def event_stroke(event):
    os_id = event.widget.tk.call("tk", "windowingsystem")
    key = event.keysym
    if os_id == "win32" and (65 <= event.keycode <= 90 or 48 <= event.keycode <= 57):
        key = chr(event.keycode)
    if os_id == "win32" and event.keycode == 188:
        key = ","
    ctrl = event.state & (8 if os_id == "aqua" else 4)
    alt = event.state & (0x20000 if os_id == "win32" else 16 if os_id == "aqua" else 8)
    return shortcuts.stroke(key, ctrl=ctrl, alt=alt, shift=event.state & 1)


class InterfaceDialog(tk.Toplevel):
    def __init__(self, desktop):
        super().__init__(desktop.root)
        self.transient(desktop.root)
        self.desktop = desktop
        self.model = ProgramSettings(desktop._plot_appearance, desktop.presentation.menus)
        self._build()

    def _build(self):
        self.minsize(760, 495)
        self.geometry(f"{min(930,self.winfo_screenwidth()-60)}x{min(650,self.winfo_screenheight()-90)}")
        self.columnconfigure(1, weight=1)
        self.rowconfigure(1, weight=1)
        self.title(tr("Program settings") + " · Raman Phase Finder")
        self.bind("<Escape>", lambda _: self.destroy())
        self.bind("<MouseWheel>", self._wheel)
        self.drafts = {}
        self.pages = {}
        self.nav = {}
        self.current = None
        self.bg = ttk.Style(self).lookup(".", "background")
        self.fg = ttk.Style(self).lookup(".", "foreground")
        left = ttk.Frame(self, padding=8, style="Frame.TFrame")
        left.grid(row=0, column=0, rowspan=3, sticky="ns", padx=12, pady=12)
        left.columnconfigure(0, minsize=185)
        self.search = tk.StringVar(self)
        search = ttk.Entry(left, textvariable=self.search, width=19)
        search.grid(row=0, column=0, sticky="ew", pady=(1, 10))
        hint = ttk.Label(search, text=tr("Find settings"), style="Muted.TLabel")
        hint.bind("<Button-1>", lambda _: search.focus_set())
        search.bind("<FocusIn>", lambda _: hint.place_forget())
        search.bind("<FocusOut>", lambda _: hint.place(x=6, rely=.5, anchor="w") if not self.search.get() else None)
        hint.place(x=6, rely=.5, anchor="w")
        for i, page in enumerate(self.model.pages, 1):
            row = tk.Frame(left, background=self.bg)
            row.grid(row=i, column=0, sticky="ew", pady=1)
            icon = tk.Label(row, text=page.symbol, background=page.color, foreground="white",
                            font=("Segoe UI Symbol", -15), width=2)
            icon.pack(side="left", padx=6, pady=7)
            label = tk.Label(row, text=tr(page.title), foreground=self.fg, background=self.bg,
                             font=("Segoe UI", -13), anchor="w", takefocus=True)
            label.pack(side="left", fill="both", expand=True)
            for widget in (row, label, icon):
                widget.bind("<Button-1>", lambda _, k=page.id: self.show_page(k))
            label.bind("<Return>", lambda _, k=page.id: self.show_page(k))
            self.nav[page.id] = (row, label)
        self.search.trace_add("write", self._filter)
        self.heading = ttk.Label(self, font=("Segoe UI", -21, "bold"))
        self.heading.grid(row=0, column=1, sticky="w", pady=(16, 10))
        self.canvas = tk.Canvas(self, highlightthickness=0, bg=self.bg)
        self.canvas.grid(row=1, column=1, sticky="nsew")
        scroll = ttk.Scrollbar(self, command=self.canvas.yview)
        scroll.grid(row=1, column=2, sticky="ns", padx=(2, 8))
        self.canvas.configure(yscrollcommand=scroll.set)
        self.content = self.canvas.create_window(0, 0, anchor="nw")
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self.content, width=e.width))
        buttons = ttk.Frame(self)
        buttons.grid(row=2, column=1, sticky="ew", pady=12)
        self.save_button = caption(ttk.Button(buttons, command=self.save), "Save")
        self.save_button.state(["selected"])
        self.save_button.pack(side="right")
        caption(ttk.Button(buttons, command=self.destroy), "Cancel").pack(side="right", padx=6)
        self.show_page("interface")

    def _wheel(self, event):
        if event.widget.winfo_class() not in ("TCombobox", "TSpinbox") and self.canvas.yview() != (0., 1.):
            self.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

    def _scroll_page(self, event):
        if self.canvas.yview() != (0., 1.):
            self.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
        return "break"

    def _filter(self, *_):
        matches, selected = self.model.filter_pages(self.search.get(), self.current)
        for page in self.model.pages:
            row, _ = self.nav[page.id]
            if page in matches:
                row.grid()
            else:
                row.grid_remove()
        self.show_page(selected.id if selected else None)

    def show_page(self, key):
        self.current = key
        for name, (row, label) in self.nav.items():
            color = "#ac2849" if key == name else self.bg
            row.configure(background=color)
            label.configure(background=color, foreground="white" if key == name else self.fg)
        if key is None:
            self.heading.configure(text=tr("No settings found"))
            self.canvas.itemconfigure(self.content, window="")
            return
        page = next(p for p in self.model.pages if p.id == key)
        self.heading.configure(text=tr(page.title))
        if key not in self.pages:
            pane = self.pages[key] = ttk.Frame(self.canvas, padding=(3, 5))
            pane.columnconfigure(0, weight=1)
            pane.bind("<Configure>", lambda _: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
            if page.hint:
                self._note(pane, tr(page.hint))
            if key in self.model.fields:
                self._fields(pane, key)
            else:
                getattr(self, "_" + key)(pane)
        self.canvas.itemconfigure(self.content, window=self.pages[key])
        if key == "plot" and (group := self.model.plot_group(self.search.get())):
            self.plot_groups.current(self._plot_keys.index(group))
            self._show_plot_group()
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        self.canvas.yview_moveto(0)

    @staticmethod
    def _note(parent, text):
        label = ttk.Label(parent, text=text, style="Muted.TLabel", wraplength=480)
        label.grid(sticky="ew", pady=(3, 10))
        label.bind("<Configure>", lambda e: label.configure(wraplength=max(200, e.width - 4)))
        return label

    @staticmethod
    def _card(parent):
        frame = ttk.Frame(parent, style="Frame.TFrame", padding=(12, 8))
        frame.grid(sticky="ew", pady=(0, 10))
        frame.columnconfigure(1, weight=1)
        return frame

    @staticmethod
    def _button(parent, text, callback):
        button = ttk.Button(parent, text=tr(text), command=callback)
        button.grid(sticky="w", pady=4)
        return button

    def _fields(self, pane, key):
        values = self.model.values[key]
        specs = self.model.fields[key]
        resets = []
        groups = tuple(dict.fromkeys(f.group for f in specs))
        if key == "plot":
            self._plot_keys = groups
            self._plot_cards = []
            self.plot_groups = ttk.Combobox(pane, state="readonly", values=tuple(tr(g) for g in groups))
            self.plot_groups.grid(sticky="ew", pady=(0, 10))
            self.plot_groups.current(0)
            self.plot_groups.bind("<<ComboboxSelected>>", self._show_plot_group)
            self.plot_groups.bind("<MouseWheel>", self._scroll_page)
            plot_controls = {}
        for group in groups:
            if group and key != "plot":
                ttk.Label(pane, text=tr(group), style="Title.TLabel").grid(sticky="w", pady=(2, 5))
            card = self._card(pane)
            if key == "plot":
                self._plot_cards.append(card)
            for row, f in enumerate(f for f in specs if f.group == group):
                ttk.Label(card, text=tr(f.label), wraplength=235).grid(row=row, column=0, sticky="w", padx=(0, 16))
                initial = values[f.key]
                if f.choices:
                    keys = tuple(k for k, _ in f.choices)
                    control = ttk.Combobox(card, state="readonly", width=16,
                                           values=tuple(tr(label) for _, label in f.choices))
                    control.current(keys.index(initial))
                    read = lambda c=control, ks=keys: ks[c.current()]
                    resets.append(lambda c=control, index=keys.index(f.default): c.current(index))
                elif f.bounds:
                    var = tk.StringVar(self, str(initial))
                    lo, hi, step = f.bounds
                    control = ttk.Spinbox(card, textvariable=var, from_=lo, to=hi, increment=step, width=9)
                    read = lambda v=var, t=type(f.default): t(v.get().replace(",", "."))
                    resets.append(lambda v=var, d=f.default: v.set(d))
                elif isinstance(f.default, str):
                    var = tk.StringVar(self, initial)
                    control = ttk.Entry(card, textvariable=var)
                    read = var.get
                    if f.color:
                        ttk.Button(card, text=tr("Color"), command=lambda v=var: self._color(v)).grid(
                            row=row, column=2, padx=(6, 0))
                    resets.append(lambda v=var, d=f.default: v.set(d))
                else:
                    var = tk.BooleanVar(self, initial)
                    control = ttk.Checkbutton(card, variable=var)
                    read = var.get
                    resets.append(lambda v=var, d=f.default: v.set(d))
                control.grid(row=row, column=1, sticky="ew", pady=5)
                if key == "plot":
                    plot_controls[f.key] = control
                    control.bind("<MouseWheel>", self._scroll_page)
                self.drafts[key, f.key] = read
        if key == "plot":
            def ratio(*_):
                custom = self.drafts["plot", "aspect_mode"]() == "Custom"
                for name in ("custom_aspect_width", "custom_aspect_height"):
                    plot_controls[name].state(["!disabled" if custom else "disabled"])
            plot_controls["aspect_mode"].bind("<<ComboboxSelected>>", ratio)
            ratio()
        def reset_fields():
            self.model.reset_page(key)
            for reset in resets:
                reset()
            if key == "plot":
                ratio()
        self._button(pane, "Reset all graph settings" if key == "plot" else "Restore defaults", reset_fields)
        if key == "plot":
            self._show_plot_group()
        if key in ACTIONS:
            self._action(pane, key)

    def _show_plot_group(self, event=None):
        for i, card in enumerate(self._plot_cards):
            if i == self.plot_groups.current():
                card.grid()
            else:
                card.grid_remove()
        self.canvas.yview_moveto(0)

    def _color(self, variable):
        try:
            self.winfo_rgb(variable.get())
            initial = variable.get()
        except tk.TclError:
            initial = "#d81b60"
        _, value = colorchooser.askcolor(initialcolor=initial, parent=self)
        if value:
            variable.set(value)

    def _instruments(self, pane):
        try:
            draft = self.model.instruments()
        except ValueError as exc:
            self._note(pane, tr(str(exc)))
            return
        card = self._card(pane)
        card.columnconfigure(0, weight=2)
        for i, label in enumerate(("Instrument", "Excitation wavelength (nm)")):
            ttk.Label(card, text=tr(label)).grid(row=0, column=i, sticky="w", padx=(0, 8))

        def add(row):
            line = card.grid_size()[1]
            name = tk.StringVar(card, row.name)
            laser = tk.StringVar(card, row.laser)
            name.trace_add("write", lambda *_: setattr(row, "name", name.get()))
            laser.trace_add("write", lambda *_: setattr(row, "laser", laser.get()))
            entry = ttk.Entry(card, textvariable=name, width=16)
            chooser = ttk.Combobox(card, textvariable=laser, values=("", *LASERS), width=11)
            chooser.bind("<MouseWheel>", self._scroll_page)
            # Keep variable wrappers alive until the row is removed.
            entry.variable, chooser.variable = name, laser
            def remove():
                draft.rows.remove(row)
                for widget in (entry, chooser, delete):
                    widget.destroy()
            delete = ttk.Button(card, text=tr("Delete"), command=remove)
            for col, widget in enumerate((entry, chooser, delete)):
                widget.grid(row=line, column=col, sticky="ew", padx=(0, 8), pady=4)
            return entry

        for row in draft.rows:
            add(row)
        self._button(pane, "Add instrument", lambda: add(draft.add()).focus_set())

    def _action(self, pane, key):
        label, command = ACTIONS[key]
        self._button(pane, label, lambda: self.save(command))

    def _about(self, pane):
        card = self._card(pane)
        for i, (name, value) in enumerate(self.model.versions("Tk", self.tk.call("info", "patchlevel"))):
            ttk.Label(card, text=tr(name)).grid(row=i, column=0, sticky="w", pady=7)
            ttk.Label(card, text=value).grid(row=i, column=1, sticky="e")
        self._note(pane, tr("Raman spectra, band analysis and phase identification."))
        self._button(pane, "Libraries and file formats", lambda: messagebox.showinfo(
            tr("Libraries and file formats"), self.model.libraries(), parent=self))
        self._action(pane, "permissions")

    def _permissions(self, pane):
        try:
            plugins = self.model.plugins()
        except ERRORS as exc:
            self._note(pane, str(exc))
            return
        combo = ttk.Combobox(pane, state="readonly", values=tuple(plugins))
        combo.grid(sticky="ew", pady=6)
        body = ttk.Frame(pane)
        body.grid(sticky="ew")
        body.columnconfigure(0, weight=1)

        def select(*_):
            for widget in body.winfo_children():
                widget.destroy()
            entry = plugins[combo.get()]
            if not isinstance(entry, Access):
                self._note(body, entry)
                return
            self._note(body, f"{entry.info.name} · {entry.info.author}\n{entry.info.identity.digest}")
            if entry.notice:
                self._note(body, entry.notice)
            flags = []
            for key, label in entry.labels.items():
                flag = tk.BooleanVar(body, entry.values[key])
                flags.append(flag)
                flag.trace_add("write", lambda *_, k=key, v=flag: entry.values.update({k: v.get()}))
                ttk.Checkbutton(body, text=label, variable=flag).grid(sticky="w", pady=4)
            self._button(body, "Clear all permissions", lambda: [v.set(False) for v in flags])
        combo.current(0)
        combo.bind("<<ComboboxSelected>>", select)
        select()
        self._action(pane, "permissions")

    def _shortcuts(self, pane):
        book = ttk.Notebook(pane)
        book.grid(sticky="ew")
        editors = {}

        def assign(command, value):
            if value is not None:
                self.model.keys[command] = value
                editors[command].set(shortcuts.display(value) or "—")
            return "break"

        def capture(event, command):
            if event.keysym not in ("Tab", "Escape"):
                return assign(command, "" if event.keysym in ("BackSpace", "Delete") else event_stroke(event))

        for processing, title in ((True, "Processing commands"), (False, "Menu commands")):
            tab = ttk.Frame(book, padding=6)
            tab.columnconfigure(1, weight=1)
            book.add(tab, text=tr(title))
            ttk.Label(tab, text=tr("Find a command or shortcut")).grid(row=0, column=0, columnspan=4, sticky="w")
            query = tk.StringVar(tab)
            ttk.Entry(tab, textvariable=query).grid(row=1, column=0, columnspan=4, sticky="ew", pady=5)
            rows = {}
            for item in self.model.commands:
                if item.processing != processing:
                    continue
                key = item.command
                value = editors[key] = tk.StringVar(tab, shortcuts.display(self.model.keys[key]) or "—")
                edit = ttk.Entry(tab, width=15, textvariable=value, state="readonly")
                edit.bind("<KeyPress>", lambda e, k=key: capture(e, k))
                widgets = (ttk.Label(tab, text=tr(item.group)), ttk.Label(tab, text=tr(item.label), wraplength=225),
                           edit, ttk.Button(tab, text="×", width=2, command=lambda k=key: assign(k, "")))
                rows[item] = widgets
                for i, widget in enumerate(widgets):
                    widget.grid(row=len(rows)+1, column=i, padx=3, pady=3, sticky="ew")
            def search(*_, var=query, items=rows):
                for item, widgets in items.items():
                    visible = self.model.key_matches(item, var.get())
                    for widget in widgets:
                        widget.grid() if visible else widget.grid_remove()
            query.trace_add("write", search)
            tab.query = query
        self._button(pane, "Restore defaults", lambda: [assign(i.command, i.default) for i in self.model.commands])

    def _storage(self, pane):
        self.storage_panel = ttk.Frame(pane)
        self.storage_panel.grid(sticky="ew")
        self.storage_panel.columnconfigure(0, weight=1)
        self.model.scan()
        self._storage_progress()

    def _storage_progress(self):
        pane = self.storage_panel
        for widget in pane.winfo_children():
            widget.destroy()
        progress = self._note(pane, tr("Checking storage…"))
        self.save_button.state(["disabled"])

        def poll():
            if not self.model.ready():
                self.after(75, poll)
                return
            progress.destroy()
            self.save_button.state(["!disabled"])
            if self.model.storage_status:
                self._note(pane, self.model.storage_status)
            self._button(pane, "Refresh", lambda: (self.model.scan(), self._storage_progress()))
            report = self.model.storage
            if report is None:
                return
            flags = {}
            def selected():
                return {k for k, v in flags.items() if v.get()}

            def toggle():
                size = sum(item.size for item in report.plan(selected()))
                clean.configure(text=tr("Free up space") + " · " + storage.size_text(size))
                clean.state(["!disabled" if selected() else "disabled"])

            def remove():
                if messagebox.askyesno(tr("Storage"), storage.confirmation(report.plan(selected())),
                                       default="no", parent=self):
                    self.model.remove(selected())
                    self._storage_progress()
            if report.options():
                card = self._card(pane)
                for i, (category, total) in enumerate(report.options()):
                    var = flags[category] = tk.BooleanVar(self, False)
                    ttk.Checkbutton(card, text=tr(category), variable=var, command=toggle).grid(
                        row=i, column=0, sticky="w", pady=4)
                    ttk.Label(card, text=storage.size_text(total)).grid(row=i, column=1, sticky="e")
                clean = self._button(pane, "Free up space", remove)
                clean.state(["disabled"])
            else:
                self._note(pane, tr("No removable files found."))
            for name, root, totals in report.areas:
                card = self._card(pane)
                ttk.Label(card, text=tr(name), style="Title.TLabel").grid(row=0, column=0, sticky="w")
                ttk.Label(card, text=storage.size_text(sum(totals.values()))).grid(row=0, column=1, sticky="e")
                ttk.Label(card, text=str(root), style="Muted.TLabel", wraplength=465).grid(
                    row=1, column=0, columnspan=2, sticky="w", pady=5)
                for i, (label, size) in enumerate(totals.most_common(), 2):
                    ttk.Label(card, text=tr(label)).grid(row=i, column=0, sticky="w", pady=3)
                    ttk.Label(card, text=storage.size_text(size)).grid(row=i, column=1, sticky="e")
            if report.skipped:
                self._note(pane, tr("Some files could not be counted."))
        self.after(50, poll)

    def _interface(self, outer):
        desktop = self.desktop
        fields = ttk.Frame(outer, style="Frame.TFrame", padding=14)
        fields.grid(sticky="ew", pady=12)
        fields.columnconfigure(1, weight=1, minsize=245)
        self.language = ttk.Combobox(fields, state="readonly", values=tuple(self.model.languages))
        self.language.current(tuple(self.model.languages.values()).index(self.model.russian))
        self.frontend = ttk.Combobox(fields, state="readonly", values=tuple(self.model.frontends.values()))
        self.frontend.current(tuple(self.model.frontends).index(self.model.frontend))
        for row, label, box in ((0, "Language", self.language), (1, "Shell", self.frontend)):
            caption(ttk.Label(fields), label).grid(row=row, column=0, sticky="w")
            box.grid(row=row, column=1, columnspan=2, sticky="e", pady=4)
        note = ttk.Label(fields, style="Muted.TLabel", wraplength=485, text=self.model.note(self.model.frontend))
        watch(self, "settings", lambda obj: obj._refresh_language(note), initial=False)
        note.grid(row=2, column=0, columnspan=3, sticky="w", pady=(5, 12))
        self.frontend.bind("<<ComboboxSelected>>", lambda _: note.configure(text=self.model.note(self._shell())))
        self.values = {}
        self.sliders = {}
        for row, (key, label) in enumerate(SCALE_LABELS.items(), 3):
            caption(ttk.Label(fields), label).grid(row=row, column=0, sticky="w")
            value = self.values[key] = tk.StringVar(self, str(getattr(self.model.scale, key)))
            slider = self.sliders[key] = ttk.Scale(fields, from_=MIN_SCALE, to=MAX_SCALE,
                                                   value=int(value.get()), command=lambda x, v=value: v.set(round(float(x))))
            slider.grid(row=row, column=1, sticky="ew", padx=15, pady=8)
            spin = ttk.Spinbox(fields, from_=MIN_SCALE, to=MAX_SCALE, width=6, textvariable=value, justify="right")
            spin.grid(row=row, column=2, sticky="e")
            ttk.Label(fields, text=" %").grid(row=row, column=3)
            value.trace_add("write", self.preview)
        caption(ttk.Button(fields, command=self.reset), "Reset to 100%").grid(
            row=6, column=1, columnspan=3, sticky="e", pady=(6, 0))

        sample = ttk.Frame(outer, style="Frame.TFrame", padding=12)
        sample.grid(sticky="ew")
        self.example = caption(ttk.Label(sample), "Example")
        self.example.pack(side="left")
        self.cell = ttk.Label(sample, text="Si   ·   520.7 cm⁻¹   ·   14 820 a.u.")
        self.cell.pack(side="left", padx=15)
        self.example_button = caption(ttk.Label(sample, background=ttk.Style(self).lookup("TButton", "background")), "Fit")
        self.example_button.pack(side="right")
        self.preview()
        extra = ttk.Frame(outer)
        extra.grid(sticky="ew", pady=10)
        self.theme = tk.StringVar(self, desktop.preferences["theme"])
        for key, label in (("dark", "Dark"), ("light", "Light")):
            caption(ttk.Radiobutton(extra, value=key, variable=self.theme), label).pack(side="left", padx=4)
        actions = ttk.Frame(outer)
        actions.grid(sticky="ew", pady=(6, 0))
        caption(ttk.Button(actions, command=desktop.configure_components), "Configure components…").pack(side="left")

    def _refresh_language(self, note):
        self.title(tr("Program settings") + " · Raman Phase Finder")
        self.model.refresh_language()
        self.language.configure(values=tuple(self.model.languages))
        self.language.current(tuple(self.model.languages.values()).index(self.model.russian))
        note.configure(text=self.model.note(self._shell()))

    def _shell(self):
        return tuple(self.model.frontends)[self.frontend.current()]

    def reset(self):
        for value in self.values.values():
            value.set("100")

    def scale_values(self):
        return Scale(**{key: int(value.get()) for key, value in self.values.items()})

    def preview(self, *_):
        try:
            scale = self.scale_values()
        except ValueError:
            return
        for key, slider in self.sliders.items():
            # Setting the underlying Tcl variable avoids invoking the slider callback again.
            slider.configure(value=getattr(scale, key))
        font = ("Segoe UI", -scale.pixels("text", 12))
        self.example.configure(font=(*font, "bold"))
        self.cell.configure(font=("Segoe UI", -scale.pixels("tables", 12)))
        self.example_button.configure(font=font, padding=(scale.pixels("buttons", 14), scale.pixels("buttons", 6)))

    def save(self, command=None):
        try:
            scale = self.scale_values()
        except ValueError:
            messagebox.showerror(self.title(), tr("Invalid interface scale."), parent=self)
            return
        options = {**self.desktop.preferences, "theme": self.theme.get()}
        try:
            for (page, key), read in self.drafts.items():
                try:
                    self.model.values[page][key] = read()
                except (ValueError, OverflowError) as exc:
                    field = next(f for f in self.model.fields[page] if f.key == key)
                    label = " · ".join(tr(part) for part in (field.group, field.label) if part)
                    raise ValueError(tr("Invalid value for {field}.").format(field=label)) from exc
            notice = self.model.commit(self._shell(), self.model.languages[self.language.get()], scale,
                                       self.desktop.edit_plot_appearance)
            if options != self.desktop.preferences:
                appearance.save_preferences(**options)
        except ERRORS as exc:
            messagebox.showerror(self.title(), str(exc), parent=self)
            return
        if self.model.refresh_keys:
            self.desktop.refresh_shortcuts()
        if self.model.changed_grants:
            self.desktop.refresh()
        self.desktop.apply_settings(options, scale)
        if notice:
            messagebox.showinfo(tr("Shell"), notice, parent=self)
        self.destroy()
        if command:
            self.model.invoke(self.desktop.presentation, command)
