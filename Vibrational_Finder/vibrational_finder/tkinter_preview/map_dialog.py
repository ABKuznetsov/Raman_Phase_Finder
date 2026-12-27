"""Tk controls for the same map, color scale and selection geometry as Qt."""
import tkinter as tk
from tkinter import filedialog, simpledialog, ttk

from vibrational_finder.interface_model.language import tr
from vibrational_finder.interface_model import map_view as view


def _button(parent, label, action, side="left"):
    button = ttk.Button(parent, text=tr(label), command=action)
    button.pack(side=side, padx=3)
    return button


def _row(parent):
    row = ttk.Frame(parent)
    row.pack(fill="x", padx=8, pady=5)
    return row


class Calibration(simpledialog.Dialog):
    def __init__(self, parent, shape):
        self.shape, self.axis_path = shape, None
        super().__init__(parent, tr("Map calibration"))

    def body(self, master):
        content = ttk.Frame(master, padding=8)
        content.pack(fill="both", expand=True)
        ttk.Label(content, text=view.dimensions(self.shape)).pack()
        self.fields = []
        for label, default in view.calibration_fields(self.parent.ui.spec.calibration, self.shape):
            row = _row(content)
            ttk.Label(row, text=tr(label)).pack(side="left")
            field = ttk.Entry(row, width=15)
            field.insert(0, default)
            field.pack(side="right")
            self.fields.append(field)
        ttk.Label(content, text=tr(view.CALIBRATION_HINT)).pack()
        self.axis = _button(_row(content), "Load shift axis from text…", self.choose_axis)
        return self.fields[0]

    def buttonbox(self):
        row = _row(self)
        _button(row, "Import", self.ok, "right")
        _button(row, "Cancel", self.cancel, "right")
        self.bind("<Return>", self.ok)
        self.bind("<Escape>", self.cancel)

    def choose_axis(self):
        self.axis_path, label = view.axis_selection(self.axis_path, lambda: filedialog.askopenfilename(
            parent=self, title=tr("One Raman shift per line"), filetypes=(("Text", "*.txt *.csv *.dat"),),
        ))
        self.axis.configure(text=label)
        for field in self.fields[:2]:
            field.state(["disabled" if self.axis_path else "!disabled"])

    def apply(self):
        self.result = tuple(f.get() for f in self.fields), self.axis_path


class MapCanvas(tk.Canvas):
    def __init__(self, parent, interaction):
        super().__init__(parent, background=view.BACKGROUND, highlightthickness=0, cursor="crosshair")
        self.ui = interaction
        self.images = {}
        self.bind("<Configure>", self.draw)
        self.bind("<ButtonPress-1>", lambda e: self.drag(e, self.ui.press))
        self.bind("<B1-Motion>", lambda e: self.drag(e, self.ui.move))
        self.bind("<ButtonRelease-1>", lambda e: self.drag(e, self.ui.release))

    def drag(self, event, action):
        action(event.x, event.y)
        self.draw()

    def draw(self, event=None):
        self.delete("all")
        self.ui.draw(self, self.winfo_width(), self.winfo_height())

    def image(self, x, y, w, h, rgb):
        key = ("left" if x < self.winfo_width()/2 else "right", y == self.winfo_height()-42 or y == self.winfo_height()-186)
        old = self.images.get(key)
        if old is None or old[0] is not rgb:
            data = f"P6\n{w} {h}\n255\n".encode() + rgb
            self.images[key] = (rgb, tk.PhotoImage(master=self, data=data, format="PPM"))
        self.create_image(x, y, image=self.images[key][1], anchor="nw")

    def text(self, x, y, label, anchor="center"):
        self.create_text(x, y, text=label, fill=view.INK, anchor={"left": "w", "right": "e"}.get(anchor, "center"))

    def axis_text(self,x,y,label,color,size,angle=0,anchor="center"):
        self.create_text(x,y,text=label,fill=color,font=("TkDefaultFont",int(size)),
                         angle=angle,anchor={"center":"center","left":"w","right":"e"}[anchor])

    def line(self, points, color, width):
        self.create_line(*points, fill=color, width=width)

    def box(self, x, y, right, bottom, color, width):
        self.create_rectangle(x, y, right, bottom, outline=color if width else "", width=width,
                              fill="" if width else color)


class _MapRenderer:
    def _tick(self):
        self.ui.tick()
        if not self.winfo_exists():
            return
        self._poll = self.after(self.ui.spec.poll_ms, self._tick)

    def _map_menu(self,event):
        if self.ui.editor.busy or not self.ui.editor.preview:
            return "break"
        if hasattr(self,"popup"):
            self.popup.destroy()
        self.popup = tk.Menu(self,tearoff=False)
        if self.ui.scene:
            for label,action in self.ui.scene.actions(event.x,event.y):
                if action!="identify" or not self.ui.editor.embedded:
                    self.popup.add_command(label=label,command=lambda a=action:self.ui.volume_action(a))
            self.popup.tk_popup(event.x_root,event.y_root)
            return "break"
        heatmap = self.ui.editor.preview.heatmap
        if heatmap.recipe:
            self.popup.add_command(label=tr("Heatmap" if heatmap.field else "By phase"),
                                   command=lambda:self.ui.request(self.ui.editor.toggle_phases))
        self.popup.add_command(label=tr("Add spectrum to project"),command=lambda:self.ui.invoke("add"))
        if not self.ui.editor.embedded:
            self.popup.add_command(label=tr("Identify phases in selection"),command=self.ui.identify)
        self.popup.tk_popup(event.x_root,event.y_root)
        return "break"

    def build_series(self):
        self.forms = {}
        row = _row(self)
        for col,maps in enumerate((True,False)):
            row.columnconfigure(col,weight=48 if maps else 52,uniform="copy")
            panel = ttk.Frame(row)
            panel.grid(row=0,column=col,sticky="ew",padx=3)
            name = ttk.Entry(panel,width=9)
            name.pack(side="left",fill="x",expand=True)
            group = ttk.Combobox(panel,width=9)
            group.pack(side="left",fill="x",expand=True,padx=3)
            def copy(m=maps,n=name,g=group):
                self.ui.copy(m,n.get(),g.get())
            button = _button(panel,"Copy to series",copy)
            self.forms[maps] = panel,name,group,button

    def series_controls(self,frame,scene,ready):
        self.widgets["plane"].configure(text=view.plane_caption(scene))
        self.widgets["volume"].configure(text="2D" if scene and not scene.slice_view else "3D")
        self.widgets["whole"].configure(text=tr(view.mean_caption(scene)))
        self.widgets["hint"].pack_forget()
        for key,show in (("stop",not ready),("keep",not self.ui.editor.embedded or (ready and self.ui.editor.changed)),
                         ("plane",bool(scene and not scene.slice_view)),
                         ("depth",bool(frame and frame.layer.data.depths)),("volume",bool(frame and frame.layer.data.depths))):
            if key not in self.widgets:
                continue
            w = self.widgets[key]
            if not show:
                w.pack_forget()
            elif not w.winfo_manager():
                w.pack(side="left",padx=3)
        band_row = self.widgets["interval"].master
        if scene or self.ui.editor.embedded:
            band_row.pack_forget()
        elif not band_row.winfo_manager():
            band_row.pack(before=self.widgets["plot"],fill="x",padx=8,pady=3)
        if self.ui.editor.embedded:
            self.widgets["info"].pack_forget()
            self.widgets["status"].master.pack_forget()
        for maps,(panel,name,group,button) in self.forms.items():
            if not (frame and self.ui.editor.embedded):
                panel.grid_remove()
                continue
            panel.grid()
            default,groups = self.ui.suggestions(maps)
            if name.get()==getattr(name,"suggested",""):
                name.delete(0,"end")
                name.insert(0,default)
            name.suggested = default
            group.configure(values=groups)
            if not group.get():
                group.set(groups[0])
            button.state(["!disabled" if ready and (not maps or self.ui.can_copy_map()) else "disabled"])

    def copied(self,maps,group):
        self.forms[maps][1].delete(0,"end")
        self.forms[maps][1].suggested = ""
        self.tabs.host.refresh()

    def reset_camera(self,event):
        if self.ui.scene and event.x<event.widget.winfo_width()*.48:
            self.ui.scene.camera = [-32,63]
            self.ui.scene.set_plane(0,0,0)
            self.ui.repaint()

    def add_row(self, items, invoke):
        if items[0].kind == "canvas":
            canvas = MapCanvas(self, self.ui)
            self.widgets[items[0].id] = canvas
            for key in ("<Button-2>","<Button-3>","<Control-Button-1>"):
                canvas.bind(key,self._map_menu)
            canvas.pack(fill="both", expand=True, padx=10, pady=4)
            for key,delta in (("<MouseWheel>",0),("<Button-4>",1),("<Button-5>",-1)):
                canvas.bind(key,lambda e,d=delta:self.ui.scroll(d or e.delta) if e.x<canvas.winfo_width()*.48 else None)
            canvas.bind("<Double-Button-1>",self.reset_camera)
            self.build_series()
            return
        row = _row(self)
        for item in items:
            def activate(*_, key=item.id):
                invoke(key)

            if item.kind == "button":
                widget = _button(row, item.label, activate)
            else:
                if item.kind == "choice":
                    widget = ttk.Combobox(row, state="readonly", width=11)
                    widget.bind("<<ComboboxSelected>>", activate)
                elif item.kind == "entry":
                    variable = self.variables[item.id] = tk.StringVar(self)
                    widget = ttk.Entry(row, width=8, textvariable=variable)
                    widget.bind("<Return>", activate)
                else:
                    widget = ttk.Label(row, text=tr(item.label) if item.label else "")
                    if item.id in ("status", "selection", "hint", "info"):
                        widget.configure(wraplength=200)
                widget.pack(side="left", fill="x", expand=item.expand, padx=4)
            self.widgets[item.id] = widget

    def display(self, item, enabled, value):
        widget = self.widgets[item.id]
        if item.kind=="status" and self.ui.editor.embedded:
            status = self.tabs.host.status
            if value or status.get()==widget.cget("text"):
                status.set(value)
        if item.kind == "canvas":
            widget.draw()
            return
        if item.kind in {"button", "entry", "choice"}:
            widget.state(["!disabled" if enabled else "disabled"])
        if item.kind == "choice":
            names, index = value
            widget.configure(values=names)
            if index >= 0:
                widget.current(index)
            else:
                widget.set("")
        elif item.kind == "entry":
            self.variables[item.id].set(value)
        elif value is not None:
            widget.configure(text=value)

    def value(self, key):
        widget = self.widgets[key]
        return widget.current() if isinstance(widget, ttk.Combobox) else widget.get()

    def choose_file(self, title):
        return filedialog.askopenfilename(parent=self, title=title, filetypes=(("NumPy", "*.npy"),))

    def calibrate(self, shape):
        dialog = Calibration(self, shape)
        if isinstance(self, tk.Toplevel):
            self.grab_set()
        return dialog.result

    def prompt(self, title, prompt, text):
        value = simpledialog.askstring(title, prompt, initialvalue=text, parent=self)
        if isinstance(self, tk.Toplevel):
            self.grab_set()
        return value


class MapDialog(_MapRenderer, tk.Toplevel):
    def __init__(self, parent, editor):
        super().__init__(parent)
        self.ui = editor.bind(self)
        self.added = False
        self.title(tr(self.ui.spec.title))
        self.transient(parent)
        self.geometry("%dx%d" % self.ui.spec.size)
        self.minsize(800, 460)
        self.widgets = {}
        self.variables = {}
        self.ui.mount()
        self.bind("<Escape>", lambda _: self.destroy())
        self.grab_set()
        self._tick()

    def finish(self, added):
        self.added = added
        self.destroy()


class _MapPanel(_MapRenderer, ttk.Frame):
    def __init__(self, parent, tabs, editor):
        super().__init__(parent)
        self.tabs = tabs
        self.widgets, self.variables = {}, {}
        self.ui = editor.bind(self)
        self.ui.mount()
        more = ttk.Menubutton(self.widgets["load"].master,text="⋯",width=3)
        more.pack(side="right")
        menu = tk.Menu(more,tearoff=False)
        def populate():
            menu.delete(0,"end")
            for key in view.extra_actions(self.ui.scene):
                menu.add_command(label=tr(self.ui._controls[key].label),command=lambda k=key:self.ui.invoke(k),
                                 state="normal" if self.ui._enabled(self.ui._controls[key]) else "disabled")
            menu.add_command(label=tr("Dock map" if tabs.floating else "Detach"),command=tabs.toggle_window)
        menu.configure(postcommand=populate)
        more.configure(menu=menu)
        self._tick()

    def finish(self, added):
        self.tabs.reset()
        if added is not None:
            self.tabs.host.refresh()
            if added=="identify":
                from vibrational_finder.plugin_api.frontend import RUN_MATCH
                self.tabs.host.phase_search(RUN_MATCH)

    def destroy(self):
        if getattr(self, "_poll", None):
            self.after_cancel(self._poll)
            self._poll = None
        super().destroy()


class MapTabs(ttk.Frame):
    def __init__(self, parent, host):
        super().__init__(parent)
        from .language import watch
        self.host = host
        self.sash = None
        self.panel = self.floating = self.project = None
        self.tabs = ttk.Notebook(self)
        self.spectrum = ttk.Frame(self)
        self.page = ttk.Frame(self.tabs)
        self.spectrum.pack(fill="both", expand=True)
        self.tabs.bind("<<NotebookTabChanged>>", self._activate)
        watch(self, "map_titles", MapTabs._translate)

    def _translate(self):
        if self.tabs.tabs():
            self.tabs.tab(0, text=tr("Spectrum"))
            self.tabs.tab(1, text=tr("Map"))

    def sync(self, view):
        project = next((node.target for node in view.project_tree if node.target.kind == "project"), None)
        if project != self.project or not view.map_count:
            self.reset()
        self.project = project
        if view.map_count and not self.tabs.tabs():
            self.spectrum.pack_forget()
            self.tabs.add(self.spectrum)
            self.tabs.add(self.page)
            self._translate()
            self.tabs.pack(fill="both", expand=True)
        elif not view.map_count and self.tabs.tabs():
            self.tabs.forget(self.page)
            self.tabs.forget(self.spectrum)
            self.tabs.pack_forget()
            self.spectrum.pack(fill="both", expand=True)

    def candidates(self, visible):
        center,workspace = self.host.center,self.host.workspace
        if visible and self.sash is not None:
            position,left,right,weight = self.sash
            self.sash = None
            workspace.add(self.host.sidebar,weight=weight)
            center.add(self.host.lower,weight=1)
            def restore():
                if self.sash is None and len(center.panes())==2:
                    workspace.sashpos(0,left)
                    workspace.sashpos(1,workspace.winfo_width()-right)
                    center.sashpos(0,position)
            # Geometry requests from both reinserted panes settle after mapping.
            self.update_idletasks()
            restore()
            self.after(80,restore)
        elif not visible and self.sash is None and len(center.panes())==2:
            left = workspace.sashpos(0)
            self.sash = (center.sashpos(0),left,workspace.winfo_width()-workspace.sashpos(1),
                         workspace.pane(self.host.sidebar,"weight"))
            center.forget(self.host.lower)
            workspace.forget(self.host.sidebar)
            self.after_idle(lambda:workspace.sashpos(0,left) if self.sash else None)

    def spectrum_view(self):
        self.candidates(True)
        if self.tabs.tabs():
            self.tabs.select(0)

    def _activate(self, event=None):
        self.candidates(self.tabs.select()!=str(self.page) or bool(self.floating))
        if self.tabs.select() != str(self.page):
            return
        if self.floating:
            self.spectrum_view()
            self.floating.lift()
        elif self.panel is None:
            try:
                editor = self.host.host.begin_map_workspace(self.host.view.revision, embedded=True)
            except ValueError as exc:
                self.host.status.set(tr(str(exc)))
                self.spectrum_view()
                return
            self._mount(editor)
        else:
            self.panel.ui.request(self.panel.ui.editor.follow_active)
            self.panel.widgets["plot"].draw()

    def _mount(self, editor):
        self.panel = _MapPanel(self.floating or self.page, self, editor)
        self.panel.pack(fill="both", expand=True)

    def show_map(self, index=None):
        self.tabs.select(self.page)
        self._activate()
        if self.panel and index is not None:
            uid = self.host.view.map_series[index][0]
            self.panel.ui.request(self.panel.ui.editor.open_saved, uid)

    def toggle_window(self):
        editor = self.panel.ui.editor
        self.panel.destroy()
        if self.floating:
            self.floating.destroy()
            self.floating = None
            self.tabs.select(self.page)
        else:
            self.spectrum_view()
            self.floating = tk.Toplevel(self)
            self.floating.title(tr("Raman maps (2D/3D)"))
            self.floating.geometry("1080x620")
            self.floating.protocol("WM_DELETE_WINDOW", self.toggle_window)
        self._mount(editor)

    def reset(self):
        self.spectrum_view()
        if self.panel:
            self.panel.ui.editor.close()
            self.panel.destroy()
            self.panel = None
        if self.floating:
            self.floating.destroy()
            self.floating = None
