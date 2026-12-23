"""Native bindings for the shared Finder toolbar and plot control specifications."""
from pathlib import Path
import tkinter as tk
from tkinter import ttk

from vibrational_finder.interface_model.commands import Command
from vibrational_finder.interface_model.language import tr
from vibrational_finder.interface_model.workspace_actions import APPEARANCE
from vibrational_finder.plugin_api.frontend import ONE_SPECTRUM
from .language import caption, choices, menu_label, watch


# Alpha icons exported from the Qt renderer's toolbar_icons at build time.
_ICONS = "import reference match match_settings bands database plugins instrument layout help more".split()


class Toolbar(ttk.Frame):
    def __init__(self, parent, desktop):
        super().__init__(parent, style="Group.TFrame", padding=(5, 4))
        self.desktop = desktop
        presentation = desktop.presentation
        self.spec = spec = presentation.spec.toolbar
        self.columnconfigure(spec.stretch_before_group, weight=1)
        self.buttons = {}
        self.groups = []
        self._icons = {}
        self._atlas = tk.PhotoImage(master=self, file=str(Path(__file__).resolve().parents[1] / "resources/toolbar.png"))
        self._width = 0
        self._visible = None
        for i, group in enumerate(presentation.groups):
            if i == spec.attachment_group:
                group = group + spec.attached_buttons
            frame = ttk.Frame(self, style="Group.TFrame", padding=3)
            col = i + (i >= spec.stretch_before_group)
            frame.grid(row=0, column=col, padx=3, sticky="w")
            self.groups.append((frame, group))
            for entry in group:
                button = ttk.Button(frame, style="Command.TButton", compound="left",
                                    command=presentation.callback("toolbar", entry.command))
                self.buttons[entry.command] = button
                if entry.command != Command.CONTEXT_HELP:
                    button.bind("<ButtonPress-1>", lambda e, item=entry: self._explain(item))
                    button.bind("<KeyPress-space>", lambda e, item=entry: self._explain(item))
                button.bind("<Enter>", lambda e, item=entry: self._hint(item))
                button.bind("<Leave>", lambda e: desktop.view and desktop._update_status(desktop.view))
        self.more = caption(ttk.Menubutton(self, compound="left"), spec.more_button.label_key)
        self.more.grid(row=0, column=len(self.groups)+1, padx=3)
        menu = tk.Menu(self.more, tearoff=False)
        self.more.configure(menu=menu)
        for source, entries in (("toolbar", presentation.toolbar), ("client", presentation.client_actions)):
            if source == "client":
                menu.add_separator()
            for entry in entries:
                menu.add_command(label=entry.label, command=presentation.callback(source, entry.command))
                menu_label(menu, entry.label_key)
                desktop._entries.append((menu, menu.index("end"), entry.command))
        self.recolor()
        self.bind("<Configure>", lambda event: self.arrange(event.width))
        watch(self, "toolbar", lambda bar: bar.arrange(bar.winfo_width(), force=True), initial=False)

    def _explain(self, item):
        if self.buttons[Command.CONTEXT_HELP].instate(["selected"]):
            self.desktop.context_help()
            self.desktop.show_help(item)
            return "break"

    def _hint(self, item):
        message = item.label
        if not self.desktop.presentation.supports(item.command):
            message += " · " + tr("Not yet available in this interface.")
        elif item.command in (Command.IDENTIFY, Command.BAND_SEARCH) and not self.desktop._band_search_available:
            message += " · " + tr("For Match, Gain, deconvolution and arPLS, select SciPy in Settings.")
        elif item.command == Command.ADD_REFERENCE:
            message = tr("Import reference card…")
        self.desktop.status.set(message)

    def recolor(self):
        y = 20 if self.desktop.preferences["theme"] == "light" else 0
        size = self.desktop.interface_scale.pixels("buttons", 20)
        for i, name in enumerate(_ICONS):
            icon = tk.PhotoImage(master=self, width=20, height=20)
            icon.tk.call(str(icon), "copy", str(self._atlas), "-from", 20*i, y, 20*i+20, y+20)
            self._icons[name] = icon if size == 20 else icon.zoom(size).subsample(20)
        self.more.configure(image=self._icons["more"])
        self.arrange(self.winfo_width(), force=True)

    def arrange(self, width, force=False):
        if width == self._width and not force:
            return
        self._width = width
        scale = self.desktop.interface_scale
        width = width * 100 / max(scale.text, scale.buttons)
        spec = self.spec
        # Match Qt's two stages: icon-only first, secondary actions in More second.
        compact = width < 2060
        hidden = set(spec.secondary) if compact else set()
        icons = set(spec.overflow_icon_only) | {"match_settings", "plugins"} if compact else set()
        if width < 1150:
            icons.update(("help", "layout", "database", "instrument"))
        if width < 820:
            icons.update(("bands", "match"))
        visible = (hidden, icons)
        if not force and self._visible == visible:
            return
        self._visible = visible
        for frame, group in self.groups:
            for entry in group:
                button = self.buttons[entry.command]
                button.pack_forget()
                if entry.id in hidden or entry.initially_hidden:
                    continue
                button.configure(image=self._icons.get(entry.icon, ""),
                                 text="" if entry.id in icons or entry.icon_only else entry.label)
                button.pack(side="left", padx=1, fill="y")


class PlotControls(ttk.Frame):
    def __init__(self, parent, desktop):
        super().__init__(parent, style="Frame.TFrame", padding=(3, 2))
        self.desktop = desktop
        spec = desktop.presentation.spec.plot_controls
        self._default_offset = spec.offset.default
        self.modes = dict(spec.display_modes)
        self.mode = ttk.Button(self, command=self._mode)
        self.aspects = spec.aspect_modes
        self.aspect = ttk.Combobox(self, state="readonly", width=12)
        choices(self.aspect, self.aspects)
        self.aspect.current(0)
        self.aspect.bind("<<ComboboxSelected>>", lambda _: self._choose_aspect())
        self.normalize = caption(ttk.Button(self, command=lambda: desktop.edit(Command.NORMALIZE_DISPLAY,
                                 value=not desktop.view.workspace.normalized)), spec.toggles[0].label_key)
        self.offset = ttk.Frame(self)
        caption(ttk.Label(self.offset), spec.offset.label_key).pack(side="left")
        self.value = tk.IntVar(self, spec.offset.default)
        self.slider = ttk.Scale(self.offset, from_=spec.offset.minimum, to=spec.offset.maximum, length=90,
                                command=self._slide, variable=self.value)
        self.slider.pack(side="left", padx=3)
        self.percent = ttk.Label(self.offset, width=5)
        self.percent.pack(side="left")
        self._timer = None
        self.calibrate = caption(ttk.Button(self, command=desktop.open_axis_calibration), spec.toggles[1].label_key)
        self.calibrate.bind("<Enter>", lambda _: desktop.status.set(
            tr(spec.toggles[1].tooltip) if Command.CALIBRATE_AXIS in desktop.active_actions
            else tr("For Match, Gain, deconvolution and arPLS, select SciPy in Settings.")))
        self.calibrate.bind("<Leave>", lambda _: desktop.view and desktop._update_status(desktop.view))
        self.black = caption(ttk.Button(self, command=lambda: desktop.edit(Command.ALL_OBSERVED_BLACK,
                             value=not desktop.view.workspace.black)), spec.toggles[2].label_key)
        self.readout = ttk.Label(self, textvariable=desktop.cursor, anchor="e", width=1)
        self.widgets = (self.mode, self.aspect, self.normalize, self.offset, self.calibrate, self.black)
        self._compact = None
        self.bind("<Configure>", lambda e: self._arrange(e.width))
        self._arrange(880)
        watch(self, "mode", lambda _: self.refresh(), initial=False)

    def _arrange(self, width):
        scale = self.desktop.interface_scale
        logical = width * 100 / max(scale.text, scale.buttons)
        columns = 6 if logical >= 750 else 3 if logical >= 410 else 2
        if columns == self._compact:
            return
        self._compact = columns
        for widget in self.widgets:
            widget.grid_forget()
        self.readout.grid_forget()
        for i, widget in enumerate(self.widgets):
            row, column = divmod(i, columns)
            widget.grid(row=row, column=column, padx=2, sticky="w")
        self.columnconfigure(6, weight=1)
        self.readout.grid(row=0, column=6, sticky="ew", padx=3)

    def _mode(self):
        old = self.desktop.view.workspace.mode
        self.desktop.edit(Command.DISPLAY_MODE, value=next(key for key in self.modes if key != old))

    def _choose_aspect(self):
        mode = self.aspects[self.aspect.current()]
        if mode == "Custom":
            self.desktop.edit_plot_appearance({"aspect_mode": mode})
            self.desktop.plot_settings()
        else:
            self.desktop.edit(APPEARANCE, value=mode)

    def _slide(self, value):
        n = round(float(value))
        self.percent.configure(text=f"{n}%")
        if self._timer is None:
            self._timer = self.after(16, self._commit)

    def _commit(self):
        self._timer = None
        n = round(self.slider.get())
        state = self.desktop.view.workspace if self.desktop.view else None
        if state and state.stacked and n != state.offset:
            self.desktop.edit(Command.DISPLAY_OFFSET, value=n)

    def refresh(self):
        view = self.desktop.view
        state = view.workspace if view else None
        actions = self.desktop.active_actions
        self.mode.configure(text=tr(self.modes[state.mode if state else ONE_SPECTRUM]))
        for widget, key in ((self.mode, Command.DISPLAY_MODE), (self.normalize, Command.NORMALIZE_DISPLAY),
                            (self.black, Command.ALL_OBSERVED_BLACK), (self.aspect, APPEARANCE),
                            (self.calibrate, Command.CALIBRATE_AXIS)):
            widget.state(["!disabled" if state and key in actions else "disabled"])
        offset_enabled = state and state.stacked and Command.DISPLAY_OFFSET in actions
        self.slider.state(["!disabled" if offset_enabled else "disabled"])
        if not offset_enabled and self._timer is not None:
            self.after_cancel(self._timer)
            self._timer = None
        self.normalize.state(["selected" if state and state.normalized else "!selected"])
        self.black.state(["selected" if state and state.black else "!selected"])
        self.aspect.current(self.aspects.index(state.aspect) if state and state.aspect in self.aspects else 0)
        if self._timer is None:
            self.value.set(state.offset if state else self._default_offset)
            self.percent.configure(text=f"{self.value.get()}%")
