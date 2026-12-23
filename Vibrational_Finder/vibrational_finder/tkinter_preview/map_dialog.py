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
        for label, default in self.parent.ui.spec.calibration:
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
        key = "scale" if h == 9 and y == self.winfo_height()-42 else "map"
        old = self.images.get(key)
        if old is None or old[0] is not rgb:
            data = f"P6\n{w} {h}\n255\n".encode() + rgb
            self.images[key] = (rgb, tk.PhotoImage(master=self, data=data, format="PPM"))
        self.create_image(x, y, image=self.images[key][1], anchor="nw")

    def text(self, x, y, label, anchor="center"):
        self.create_text(x, y, text=label, fill=view.INK, anchor={"left": "w", "right": "e"}.get(anchor, "center"))

    def line(self, points, color, width):
        self.create_line(*points, fill=color, width=width)

    def box(self, x, y, right, bottom, color, width):
        self.create_rectangle(x, y, right, bottom, outline=color if width else "", width=width,
                              fill="" if width else color)


class MapDialog(tk.Toplevel):
    def __init__(self, parent, editor):
        super().__init__(parent)
        self.ui = editor.bind(self)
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

    def _tick(self):
        self.ui.tick()
        self.after(self.ui.spec.poll_ms, self._tick)

    def add_row(self, items, invoke):
        if items[0].kind == "canvas":
            canvas = MapCanvas(self, self.ui)
            self.widgets[items[0].id] = canvas
            canvas.pack(fill="both", expand=True, padx=10, pady=4)
            return
        row = _row(self)
        for item in items:
            def activate(*_, key=item.id):
                invoke(key)

            if item.kind == "button":
                widget = _button(row, item.label, activate)
            else:
                if item.kind == "choice":
                    widget = ttk.Combobox(row, state="readonly")
                    widget.bind("<<ComboboxSelected>>", activate)
                elif item.kind == "entry":
                    variable = self.variables[item.id] = tk.StringVar(self)
                    widget = ttk.Entry(row, width=11, textvariable=variable)
                    widget.bind("<Return>", activate)
                else:
                    widget = ttk.Label(row, text=tr(item.label) if item.label else "")
                    if item.kind == "status":
                        widget.configure(wraplength=340)
                widget.pack(side="left", fill="x", expand=item.expand, padx=4)
            self.widgets[item.id] = widget

    def display(self, item, enabled, value):
        widget = self.widgets[item.id]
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
        self.grab_set()
        return dialog.result

    def prompt(self, title, prompt, text):
        value = simpledialog.askstring(title, prompt, initialvalue=text, parent=self)
        self.grab_set()
        return value

    def finish(self, added):
        self.destroy()
