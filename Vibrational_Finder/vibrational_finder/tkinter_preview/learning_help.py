"""Tk controls for the shared offline guide. No global bindings replace application shortcuts."""
import tkinter as tk
from tkinter import ttk, messagebox
from tkinter.scrolledtext import ScrolledText

from vibrational_finder.interface_model import learning as learn
from vibrational_finder.interface_model import database_guide as db
from vibrational_finder.interface_model.commands import Command
from vibrational_finder.interface_model.language import tr
from vibrational_finder.interface_model.plugin_presentation import PluginCatalog
from vibrational_finder.interface_model.result_help import result_pages
from .language import caption, choices, watch


def reader(parent, content):
    dialog = tk.Toplevel(parent)
    dialog.transient(parent.winfo_toplevel())
    dialog.bind("<Escape>", lambda e: dialog.destroy())
    selector = ttk.Combobox(dialog, state="readonly")
    selector.pack(fill="x", padx=12, pady=10)
    body = ScrolledText(dialog, wrap="word", font="TkDefaultFont", width=72, height=26,
                        padx=12, pady=10, spacing3=4, relief="flat")
    body.pack(fill="both", expand=True, padx=12)
    pages = []
    def select(event=None):
        body.configure(state="normal")
        body.delete("1.0", "end")
        body.insert("1.0", pages[selector.current()][1])
        body.configure(state="disabled")
        body.yview_moveto(0)
    def translate(owner):
        title, items = content()
        owner.title(title)
        index = max(0, selector.current())
        pages[:] = items
        selector.configure(values=[name for name, _ in pages])
        selector.current(min(index, len(pages)-1))
        select()
    selector.bind("<<ComboboxSelected>>", select)
    watch(dialog, "help-content", translate)
    caption(ttk.Button(dialog, command=dialog.destroy), "Close").pack(anchor="e", padx=12, pady=10)
    return dialog


def plugin_help(parent, descriptor):
    if learn.plugin_article(descriptor):
        parent._raman_help = descriptor
        ttk.Button(parent, width=3, text="?", command=lambda: reader(
            parent, lambda: (tr("Help"), [learn.plugin_article(descriptor)]))).pack(anchor="e")


def controls(w):
    bar, side = w.controls, w.sidebar
    items = {spec.id: w.buttons[spec.command] for spec in w.presentation.toolbar if spec.command in w.buttons}
    items.update(more=w.toolbar.more, tree=w.tree, series=w.add_series, plot=w.plot,
                 mode=bar.mode, aspect=bar.aspect, normalize=bar.normalize, offset=bar.slider,
                 calibrate=bar.calibrate, black=bar.black, elements=side.canvas, query=side.query,
                 find=side.find, clear=side.clear, candidates=w.candidates, accepted=side.accepted,
                 result=w.result_help, processing=side.processing, details=side.measurement)
    return items


def box(widget, root, column=None):
    x = widget.winfo_rootx() - root.winfo_rootx()
    y = widget.winfo_rooty() - root.winfo_rooty()
    width, height = widget.winfo_width(), widget.winfo_height()
    if column is not None:
        widths = [widget.column(name, "width") for name in widget["columns"]]
        left = sum(widths[:column]) - round(widget.xview()[0] * sum(widths))
        x += max(left, 0)
        width = min(width, left+widths[column])-max(0, left)
        height = min(32, height)
    return x, y, width, height


class Mark:
    def __init__(self, root):
        self.root = root
        self.frames = [tk.Frame(root, bg="#a477ff", borderwidth=0) for _ in range(4)]

    def hide(self):
        for frame in self.frames:
            frame.place_forget()

    def point(self, x, y, width, height):
        if width < 4 or height < 4:
            self.hide()
            return
        for frame, bounds in zip(self.frames, ((x,y,width,2), (x,y+height-2,width,2),
                                               (x,y,2,height), (x+width-2,y,2,height))):
            a, b, c, d = bounds
            frame.place(x=a, y=b, width=c, height=d)
            frame.lift()


class ContextHelpController:
    def __init__(self, desktop):
        self.host = desktop
        self.root = desktop.root
        self.button = desktop.buttons[Command.CONTEXT_HELP]
        self.highlight = Mark(self.root)
        self.coach = self.popup = None
        self.enabled = False
        self.cursors = {}
        self.tag = "RamanHelp" + str(id(self))
        for event in ("<Enter>", "<Motion>", "<ButtonPress>", "<ButtonRelease>", "<KeyPress>",
                      "<KeyRelease>", "<MouseWheel>"):
            self.root.bind_class(self.tag, event, self.intercept)

    def toggle(self):
        self.enabled = not self.enabled
        if self.enabled:
            self.button.state(["selected"])
            self.by_widget = {widget: key for key, widget in controls(self.host).items()}
            self._attach(self.root)
            self.host.status.set(tr("Esc or Help to exit"))
        else:
            self.button.state(["!selected"])
            for widget, cursor in self.cursors.items():
                try:
                    widget.bindtags(tuple(t for t in widget.bindtags() if t != self.tag))
                    if cursor is not None:
                        widget.configure(cursor=cursor)
                except tk.TclError:
                    pass
            self.cursors.clear()
            self.highlight.hide()
            if self.popup:
                self.popup.destroy()
                self.popup = None
            if self.host.view:
                self.host._update_status(self.host.view)

    def _attach(self, widget):
        if isinstance(widget, tk.Toplevel):
            return
        widget.bindtags((self.tag, *widget.bindtags()))
        self.cursors[widget] = None
        try:
            self.cursors[widget] = widget.cget("cursor")
            widget.configure(cursor="question_arrow")
        except tk.TclError:
            pass
        for child in widget.winfo_children():
            self._attach(child)

    def intercept(self, event):
        widget = event.widget
        if event.type == tk.EventType.KeyPress and event.keysym == "Escape":
            self.toggle()
            return "break"
        if widget == self.button and event.type in (tk.EventType.ButtonPress, tk.EventType.ButtonRelease):
            if event.type == tk.EventType.ButtonRelease:
                self.toggle()
            return "break"
        if widget in self.highlight.frames or event.type not in (
                tk.EventType.Enter, tk.EventType.Motion, tk.EventType.ButtonPress):
            return "break"
        while widget not in self.by_widget and not hasattr(widget, "_raman_help") and widget != self.root:
            widget = widget.master
        if widget == self.root:
            widget = event.widget
        key = self.by_widget.get(widget, "workspace")
        column = None
        if widget == self.host.candidates:
            number = widget.identify_column(event.x)
            if number and 1 <= int(number[1:]) <= len(learn.COLUMNS):
                column = int(number[1:])-1
                key = learn.COLUMNS[column]
        elif widget == self.host.sidebar.tabs:
            try:
                key = tuple(self.host.sidebar.pages)[widget.index(f"@{event.x},{event.y}")]
            except tk.TclError:
                pass
        self.highlight.point(*box(widget, self.root, column))
        if event.type == tk.EventType.ButtonPress:
            topic = learn.plugin_article(getattr(widget, "_raman_help", None)) or learn.article(key)
            self._show(topic, event.x_root, event.y_root)
        return "break"

    def _show(self, topic, x, y):
        if self.popup:
            self.popup.destroy()
        win = self.popup = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.transient(self.root)
        win.configure(background="#a477ff")
        pane = tk.Frame(win, background="#261e33", padx=13, pady=12)
        pane.pack(padx=2, pady=2)
        for i, text in enumerate((*topic, tr("Esc or Help to exit"))):
            tk.Label(pane, text=text, wraplength=355, justify="left", anchor="w", bg="#261e33",
                     fg="#ffffff" if i == 1 else "#dac2ff",
                     font="TkHeadingFont" if i == 0 else "TkDefaultFont").pack(fill="x", pady=4)
        win.bind("<Button-1>", lambda e: win.withdraw())
        win.bind("<Escape>", lambda e: self.toggle())
        win.update_idletasks()
        if x+16+win.winfo_reqwidth() > win.winfo_screenwidth():
            x -= win.winfo_reqwidth()+32
        y = min(y+10, win.winfo_screenheight()-win.winfo_reqheight()-10)
        win.geometry(f"+{max(0,x+16)}+{max(0,y)}")
        win.lift()

    def open(self, page):
        if self.enabled:
            self.toggle()
        w, v = self.host, self.host.view
        if page == "databases":
            DatabaseGuide(w)
        elif page == "learn":
            if self.coach is None:
                self.coach = LearningDialog(self)
            self.coach.deiconify()
            self.coach.lift()
        elif page == "demo":
            if w.project_notes.flush():
                try:
                    w.host.open_map_demo(v.revision)
                    w.refresh()
                    w.map_tabs.show_map()
                except (ValueError,OSError) as exc:
                    messagebox.showwarning(tr("Help"),tr(str(exc)),parent=self.root)
        elif page == "training_demo":
            from vibrational_finder.apps.learning_demo import launch_demo
            if not learn.demo_mode():
                try:
                    launch_demo("tkinter")
                except OSError as exc:
                    messagebox.showerror(tr("Help"), str(exc), parent=self.root)
        elif page == "result":
            selection = w.candidates.selection()
            row = w._rows.get(selection[0]) if selection else None
            name = v.measurement.name if v.measurement else ""
            reader(self.root, lambda: result_pages(row, name, selected=bool(selection)))
        else:
            catalog = PluginCatalog(v.menus, v.panels, v.workspaces, v.plugin_actions)
            reader(self.root, lambda: learn.pages(page, catalog))


def offer_databases(desktop):
    from vibrational_finder.plugin_api.frontend import LIST_SOURCE_SETTINGS
    root = desktop.root
    if any(isinstance(child, DatabaseGuide) for child in root.winfo_children()):
        return
    if desktop._sources is not None and desktop._sources.winfo_exists():
        return
    if desktop.view is None or LIST_SOURCE_SETTINGS not in desktop.active_actions or root.grab_current():
        root.after(300, lambda: offer_databases(desktop))
        return
    if db.should_offer(desktop.view.reference_sources or None):
        DatabaseGuide(desktop)


class DatabaseGuide(tk.Toplevel):
    def __init__(self, desktop):
        super().__init__(desktop.root)
        self.desktop = desktop
        self.withdraw()
        watch(self, "title", lambda obj: obj.title(tr(db.TITLE)))
        self.transient(desktop.root)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda _: self.close())
        frame = ttk.Frame(self, padding=18)
        frame.pack(fill="both", expand=True)

        def section(title, text):
            caption(ttk.Label(frame, style="Title.TLabel"), title).pack(anchor="w", pady=(8, 4))
            caption(ttk.Label(frame, wraplength=490, justify="left"), text).pack(fill="x", pady=(0, 7))

        online = db.downloads_enabled()
        section(db.HEADING, db.INTRO if online else db.NO_NETWORK)
        self.sources = {}
        for item in db.SOURCES:
            flag = tk.BooleanVar(self, item == db.SOURCES[0])
            self.sources[item.source_id] = flag
            box = caption(ttk.Checkbutton(frame, variable=flag, command=self._update_button), item.label)
            box.pack(anchor="w", pady=(0, 4))
            if not online:
                box.state(["disabled"])
        for heading, text in db.SEARCH:
            section(heading, text)
        self.hide_next = tk.BooleanVar(self, db.hidden())
        caption(ttk.Checkbutton(frame, variable=self.hide_next), db.HIDE).pack(anchor="w", pady=(8, 12))
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x")
        self.manage = caption(ttk.Button(buttons, command=lambda: self.close("manage")), db.MANAGE)
        self.manage.pack(side="left")
        self.download = caption(ttk.Button(buttons, style="Emphasis.TButton",
                                           command=lambda: self.close("download")), db.GET)
        self.download.pack(side="right")
        self.later = caption(ttk.Button(buttons, command=self.close), db.LATER)
        self.later.pack(side="right", padx=6)
        self._update_button()
        self.update_idletasks()
        x = desktop.root.winfo_rootx() + (desktop.root.winfo_width()-self.winfo_reqwidth())//2
        y = desktop.root.winfo_rooty() + (desktop.root.winfo_height()-self.winfo_reqheight())//2
        self.geometry(f"+{max(0,x)}+{max(0,y)}")
        self.deiconify()
        self.later.focus_set()
        self.grab_set()

    def _selected(self):
        return db.selected_sources(key for key, flag in self.sources.items() if flag.get())

    def _update_button(self):
        enabled = db.downloads_enabled() and self._selected()
        self.download.state(["!disabled" if enabled else "disabled"])

    def close(self, action=None):
        try:
            db.remember(self.hide_next.get())
        except OSError:
            self.desktop.status.set(tr(db.SAVE_ERROR))
        selected = self._selected() if action == "download" and db.downloads_enabled() else None
        self.destroy()
        if action:
            self.desktop.databases(download=selected)


class LearningDialog(tk.Toplevel):
    def __init__(self, controller):
        super().__init__(controller.root)
        self.controller = controller
        self.host = controller.host
        self.transient(controller.root)
        watch(self, "title", lambda obj: obj.title(tr("Learn Finder")))
        self.highlight = Mark(controller.root)
        self.model = learn.Coach(self)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda e: self.close())
        pane = ttk.Frame(self, padding=14)
        pane.pack(fill="both", expand=True)
        self.routes = ttk.Combobox(pane, state="readonly")
        choices(self.routes, tuple(name for name, _ in learn.ROUTES.values()))
        self.routes.current(tuple(learn.ROUTES).index(self.model.guide.route))
        self.routes.bind("<<ComboboxSelected>>", lambda e: self.model.select(self.routes.current()))
        self.routes.pack(fill="x", pady=(0, 7))
        self.labels = [ttk.Label(pane, wraplength=422, justify="left", anchor="w") for _ in range(5)]
        self.labels[1].configure(style="Title.TLabel")
        for label in self.labels:
            label.pack(fill="x", pady=5)
        buttons = ttk.Frame(pane)
        buttons.pack(side="bottom", fill="x", pady=(8,0))
        self.actions = {}
        for i, action in enumerate(learn.ACTIONS):
            button = ttk.Button(buttons, command=lambda key=action: self.model.act(key))
            self.actions[action] = button
            buttons.columnconfigure(i%3, weight=1, uniform="action", minsize=140)
            button.grid(row=i//3, column=i%3, sticky="ew", padx=2, pady=2)
        demo = (caption(ttk.Label(buttons), learn.DEMO_LABEL) if learn.demo_mode() else
                caption(ttk.Button(buttons, command=lambda: controller.open("training_demo")), learn.DEMO_BUTTON))
        demo.grid(row=2, column=1, columnspan=2, sticky="ew", padx=2)
        watch(self, "lesson", lambda obj: obj.model.refresh())
        self.timer = self.after(learn.INTERVAL_MS, self.tick)

    def read_state(self, sources, preset):
        w = self.host
        v, side = w.view, w.sidebar
        ws = v.workspace
        scored, gain = learn.scores(w._rows.values())
        return learn.facts(v.measurement.name if v.measurement else "", preset=preset, sources=(*sources,*v.reference_sources),
                           tab=next((k for k, page in side.pages.items() if str(page)==side.tabs.select()), ""),
                           series=ws and ws.series, query=side.query.get().strip(),
                           clear=not side._states and not side.query.get().strip(),
                           bands=v.band_plot.markers, band_selected=v.selected_band, candidates=w._rows or w._cards,
                           scored=scored, gain=gain, preview=w.candidates.selection(),
                           accepted=side.accepted.get_children(),
                           multiple=sum(item.target.kind == "spectrum" for item in v.project_tree)>1,
                           checked=ws and len(ws.checked)>1, overlay=ws and ws.stacked,
                           normalized=ws and ws.normalized, offset=ws and ws.offset != 10, black=ws and ws.black,
                           grid=w._plot_appearance.get("grid_visible"), saved=v.project_has_path and not v.project_modified)

    def render(self, header, title, task, details, status, buttons):
        for label, value in zip(self.labels, (header, title, task, details, status)):
            label.configure(text=value)
        for key, label, enabled in buttons:
            self.actions[key].configure(text=label, state="normal" if enabled else "disabled")

    def mark(self, key, reveal):
        w = self.host
        tab = ("elements" if key in learn.ELEMENTS else "processing" if key in learn.PROCESSING
               else "details" if key == "details" else None)
        if tab and reveal:
            w.sidebar.tabs.select(w.sidebar.pages[tab])
            w.root.update_idletasks()
        column = learn.COLUMNS.index(key) if key in learn.COLUMNS else None
        items = controls(w)
        widget = w.candidates if column is not None else items.get(key)
        if key in learn.PROCESSING:
            widget = w.sidebar.processing.selector
        if not widget or not widget.winfo_ismapped():
            widget = w.sidebar.tabs if tab else w.toolbar.more if w.toolbar.more.winfo_ismapped() else w.menu_bar
            column = None
            if key in ("export", "residual") and not w._native_menu:
                name = "file" if key == "export" else "search"
                index = next(i for i, section in enumerate(w.presentation.menus) if section.id == name)
                item = w._menu_buttons[index]
                widget = item if item.winfo_ismapped() else w._more_menus
        if column is not None and reveal:
            widget.xview_moveto(0 if column < 3 else 1)
        bounds = box(widget, w.root, column)
        self.highlight.point(*bounds)
        if reveal:
            x = w.root.winfo_rootx()
            if bounds[0]+bounds[2]/2 < w.root.winfo_width()/2:
                x += w.root.winfo_width()-self.winfo_width()-16
            self.geometry(f"+{max(0,x)}+{max(0,w.root.winfo_rooty()+100)}")

    def unmark(self):
        self.highlight.hide()

    def tick(self):
        self.model.tick()
        self.timer = self.after(learn.INTERVAL_MS, self.tick)

    def finish(self):
        self.host.status.set(tr("Training complete"))
        self.close()

    def close(self):
        self.after_cancel(self.timer)
        for frame in self.highlight.frames:
            frame.destroy()
        self.controller.coach = None
        self.destroy()
