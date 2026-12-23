"""Render the shared plugin panel, menu and workspace descriptions with Tk."""

from dataclasses import replace
import tkinter as tk
from tkinter import simpledialog, ttk

from vibrational_finder.interface_model.language import tr
from vibrational_finder.interface_model.method_editor import editor_parameters
from vibrational_finder.interface_model.plugin_presentation import HOST_VIEWS, PROCESSING_TARGET, panel_actions
from vibrational_finder.interface_model.scientific_results import result_label
from vibrational_finder.plugin_api.frontend import CANCEL_PLUGIN_ACTION, CLEAR_PLUGIN_LAYERS, RUN_PLUGIN_ACTION

from .language import caption


def _enabled(widget, value):
    widget.state(["!disabled" if value else "disabled"])


class ScrollFrame(ttk.Frame):
    def __init__(self, parent, *, height=220):
        super().__init__(parent)
        canvas = tk.Canvas(self, height=height, width=200, borderwidth=0, highlightthickness=0,
                           background=ttk.Style(self).lookup("TFrame", "background"))
        scrollbar = ttk.Scrollbar(self, command=canvas.yview)
        scrollbar.pack(side="right", fill="y")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        self.body = ttk.Frame(canvas, padding=(3, 2))
        window = canvas.create_window(0, 0, anchor="nw", window=self.body)
        self.body.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox(window)))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window, width=event.width))
        canvas.bind("<MouseWheel>", lambda event: canvas.yview_scroll(-int(event.delta / 120), "units"))


class ParameterForm(ttk.Frame):
    def __init__(self, parent, descriptor):
        super().__init__(parent)
        self.descriptor = descriptor
        self.fields = {}
        self.columnconfigure(1, weight=1)
        for row, field in enumerate(descriptor.parameters):
            ttk.Label(self, text=field.label, wraplength=160).grid(row=row, column=0, sticky="w", padx=(0, 5))
            editor = ttk.Spinbox(self, from_=field.minimum, to=field.maximum, increment=field.step, width=12)
            editor.insert(0, str(field.default))
            editor.grid(row=row, column=1, sticky="ew", pady=2)
            self.fields[field.id] = editor

    def values(self):
        return editor_parameters(self.descriptor, {key: field.get() for key, field in self.fields.items()})


class ParameterPicker(simpledialog.Dialog):
    def __init__(self, parent, descriptor):
        self.descriptor = descriptor
        super().__init__(parent, descriptor.label)

    def body(self, parent):
        self.form = ParameterForm(parent, self.descriptor)
        self.form.pack(fill="both", expand=True)
        self.error = ttk.Label(parent, wraplength=380)
        self.error.pack(fill="x")
        return next(iter(self.form.fields.values()), self.form)

    def validate(self):
        try:
            self.result = self.form.values()
        except ValueError as exc:
            self.error.configure(text=str(exc))
            return False
        return True


class ArtifactPicker(simpledialog.Dialog):
    def __init__(self, parent, title, items):
        self.items = items
        super().__init__(parent, title)

    def body(self, parent):
        self.combo = ttk.Combobox(parent, state="readonly", width=55,
                                 values=[f"{i}. {result_label(a)}" for i, a in enumerate(self.items, 1)])
        self.combo.pack(fill="x")
        self.combo.current(0)
        return self.combo

    def apply(self):
        self.result = self.items[self.combo.current()].ref


class PluginPanel(ttk.Frame):
    def __init__(self, parent, panel, actions, owner, *, workspace=None):
        super().__init__(parent, padding=4)
        self.panel, self.owner, self.workspace = panel, owner, workspace
        self.actions = tuple((a.route, a.descriptor) for a in actions)
        self.buttons = {}
        self.result_buttons = []
        ttk.Label(self, style="Title.TLabel", text=panel.title, wraplength=275).pack(fill="x", pady=2)
        if isinstance(panel.description, str) and panel.description:
            ttk.Label(self, text=panel.description[:2000], wraplength=275, justify="left").pack(fill="x", pady=3)
        for action in actions:
            route = replace(action.route, workspace_id=workspace)
            group = ttk.LabelFrame(self, text=action.descriptor.label, padding=5)
            group.pack(fill="x", pady=3)
            if isinstance(action.descriptor.description, str) and action.descriptor.description:
                ttk.Label(group, text=action.descriptor.description[:2000], wraplength=260,
                          justify="left").pack(fill="x")
            form = ParameterForm(group, action.descriptor)
            form.pack(fill="x")
            error = ttk.Label(group, wraplength=260)
            error.pack(fill="x")

            def invoke(selected=route, edits=form, notice=error):
                try:
                    values = edits.values()
                except ValueError as exc:
                    notice.configure(text=str(exc))
                    return
                receipt = owner.invoke(selected, values)
                notice.configure(text="" if receipt else owner.desktop.status.get())

            button = caption(ttk.Button(group, command=invoke), "Run")
            button.pack(fill="x")
            self.buttons[action.route] = button
        for result in panel.result_views:
            button = ttk.Button(self, text=tr(result.title),
                                command=lambda selected=result: owner.show_panel_result(panel.id, selected, self))
            button.pack(fill="x", pady=2)
            self.result_buttons.append((result, button))
        self.sync(actions, owner.desktop.view)

    def sync(self, actions, view):
        available = {a.id for a in view.actions}
        for action in actions:
            _enabled(self.buttons[action.route], action.enabled and RUN_PLUGIN_ACTION in available)
        kinds = {item.ref.kind for item in view.scientific_results}
        for result, button in self.result_buttons:
            _enabled(button, result.artifact_kind in kinds)


class PluginViews:
    def __init__(self, desktop):
        self.desktop = desktop
        self.panel_host = None
        self.panel_widget = None
        self.workspace = None
        self.workspace_spec = None
        self.workspace_panels = []
        self._menu_state = self._event = None
        self.result_window = None
        menu = desktop.menus["plugins"]
        self.menu = tk.Menu(menu, tearoff=False)
        self.workspace_menu = tk.Menu(self.menu, tearoff=False)
        menu.add_cascade(label=tr("Plugin views and commands"), menu=self.menu, state="disabled")
        self.menu_index = menu.index("end")
        self.search = caption(ttk.Menubutton(desktop.toolbar), "Plugin tools")
        self.search.grid(row=0, column=len(desktop.toolbar.groups) + 2, padx=3)
        self.search_menu = tk.Menu(self.search, tearoff=False)
        self.search.configure(menu=self.search_menu)
        self.search.grid_remove()
        processing = desktop.sidebar.pages["processing"]
        self.shortcuts = caption(ttk.Menubutton(processing), "Plugin panels")
        self.shortcut_menu = tk.Menu(self.shortcuts, tearoff=False)
        self.shortcuts.configure(menu=self.shortcut_menu)

    def retranslate(self):
        self._menu_state = None
        if self.desktop.view is not None:
            self._menus(self.desktop.view)

    def _panel_actions(self, panel_id):
        return panel_actions(self.desktop.view.plugin_actions, panel_id)

    def _menus(self, view):
        action_ids = frozenset(a.id for a in view.actions)
        state = (view.menus, view.panels, view.workspaces, view.plugin_actions,
                 action_ids & {RUN_PLUGIN_ACTION, CANCEL_PLUGIN_ACTION, CLEAR_PLUGIN_LAYERS}, tr("Plugin panels"))
        if state == self._menu_state:
            return
        self._menu_state = state
        panels = tuple(p for p in view.panels if p.target_id == PROCESSING_TARGET)
        for native, target in ((self.menu, "menu.plugins"), (self.search_menu, "toolbar.search")):
            native.delete(0, "end")
            declaration = next((item for item in view.menus if item.target_id == target), None)
            if declaration is not None:
                for action in view.plugin_actions:
                    if action.route.target != target or action.descriptor.id not in declaration.action_ids:
                        continue
                    native.add_command(label=action.descriptor.label, command=lambda item=action: self.ask_action(item),
                                       state="normal" if action.enabled and RUN_PLUGIN_ACTION in action_ids else "disabled")
        self.shortcut_menu.delete(0, "end")
        for panel in panels:
            self.shortcut_menu.add_command(label=panel.title, command=lambda key=panel.id: self.open_panel(key))
        if panels:
            if not self.shortcuts.winfo_manager():
                siblings = self.shortcuts.master.pack_slaves()
                self.shortcuts.pack(fill="x", pady=(0, 3), **({"before": siblings[0]} if siblings else {}))
        else:
            self.shortcuts.pack_forget()
        for panel in view.panels:
            self.menu.add_command(label=panel.title, command=lambda key=panel.id: self.open_panel(key))
        if view.workspaces:
            self.workspace_menu.delete(0, "end")
            for workspace in view.workspaces:
                self.workspace_menu.add_command(label=workspace.title, command=lambda key=workspace.id: self.open_workspace(key))
            self.menu.add_cascade(label=tr("Plugin workspaces"), menu=self.workspace_menu)
        if CLEAR_PLUGIN_LAYERS in action_ids:
            self.menu.add_command(label=tr("Clear plugin overlays"),
                                  command=lambda: self.desktop._submit_panel(CLEAR_PLUGIN_LAYERS))
        if CANCEL_PLUGIN_ACTION in action_ids:
            self.menu.add_command(label=tr("Cancel plugin action"), command=self.cancel)
        self.desktop.menus["plugins"].entryconfigure(
            self.menu_index, state="normal" if self.menu.index("end") is not None else "disabled",
            label=tr("Plugin views and commands"),
        )
        if self.search_menu.index("end") is None:
            self.search.grid_remove()
        else:
            self.search.grid()

    def invoke(self, route, values):
        return self.desktop._submit_panel(RUN_PLUGIN_ACTION, plugin_action=route, parameters=values)

    def ask_action(self, action):
        values = ParameterPicker(self.desktop.root, action.descriptor).result if action.descriptor.parameters else {}
        if values is not None:
            self.invoke(action.route, values)

    def cancel(self):
        view = self.desktop.view
        if view.plugin_running and view.jobs:
            self.desktop._submit_panel(CANCEL_PLUGIN_ACTION, targets=(view.jobs[-1].target,))

    def open_panel(self, key):
        panel = next((panel for panel in self.desktop.view.panels if panel.id == key), None)
        if panel is None:
            return
        if self.panel_widget is not None and self.panel_widget.panel == panel:
            self.desktop.show_tab("processing")
            return
        self.close_panel()
        self.desktop.show_tab("processing")
        sidebar = self.desktop.sidebar
        sidebar.processing.pack_forget()
        self.panel_host = ttk.Frame(sidebar.pages["processing"])
        self.panel_host.pack(fill="both", expand=True)
        close = caption(ttk.Button(self.panel_host, command=self.close_panel), "Close plugin panel")
        close.pack(side="bottom", fill="x")
        scroll = ScrollFrame(self.panel_host)
        scroll.pack(fill="both", expand=True)
        self.panel_widget = PluginPanel(scroll.body, panel, self._panel_actions(key), self)
        self.panel_widget.pack(fill="x")

    def close_panel(self, *, cancel=True):
        if self.panel_host is None:
            return
        route = self.desktop.view.plugin_running
        key = self.panel_widget.panel.id
        self.panel_host.destroy()
        self.panel_widget = self.panel_host = None
        self.desktop.sidebar.processing.pack(fill="both", expand=True)
        if cancel and route and route.panel_id == key and route.workspace_id is None:
            self.cancel()

    def open_workspace(self, key):
        view = self.desktop.view
        spec = next((workspace for workspace in view.workspaces if workspace.id == key), None)
        if spec is None:
            return
        self.close_workspace()
        window = self.workspace = tk.Toplevel(self.desktop.root)
        self.workspace_spec = spec
        window.title(spec.title)
        window.geometry("780x560")
        window.transient(self.desktop.root)
        window.protocol("WM_DELETE_WINDOW", self.close_workspace)
        window.bind("<Escape>", lambda _: self.close_workspace())
        regions = {}
        for region in ("main", "sidebar", "bottom"):
            views = tuple(item for item in spec.views if item.region == region)
            if not views:
                continue
            area = ScrollFrame(window, height=120 if region == "bottom" else 320)
            column = int(region == "sidebar")
            row = int(region == "bottom")
            area.grid(row=row, column=column, columnspan=2 if row else 1, sticky="nsew", padx=4, pady=4)
            window.columnconfigure(column, weight=2 if region == "main" else 1)
            window.rowconfigure(row, weight=1 if row == 0 else 0)
            regions[region] = area.body
        panels = {panel.id: panel for panel in view.panels}
        for item in spec.views:
            frame = regions[item.region]
            if item.kind == "panel":
                widget = PluginPanel(frame, panels[item.view_id], self._panel_actions(item.view_id), self, workspace=key)
                self.workspace_panels.append(widget)
            else:
                commands = {"scientific-results": self.desktop.scientific_results,
                            "processing": self._show_processing}
                widget = caption(ttk.Button(frame, command=commands[item.view_id]), HOST_VIEWS[item.view_id])
            widget.pack(fill="x", pady=3)

    def _show_processing(self):
        self.close_panel()
        self.desktop.show_tab("processing")

    def close_workspace(self, *, cancel=True):
        if self.workspace is None:
            return
        key = self.workspace_spec.id
        self.workspace.destroy()
        self.workspace = self.workspace_spec = None
        self.workspace_panels.clear()
        route = self.desktop.view.plugin_running
        if cancel and route and route.workspace_id == key:
            self.cancel()

    def _show_result(self, refs, title, parent, *, panel=None):
        view = self.desktop.view
        artifacts = tuple(item for item in view.scientific_results if item.ref in refs)
        if not artifacts:
            return
        selected = artifacts[0].ref if len(artifacts) == 1 else ArtifactPicker(parent, title, artifacts).result
        current = self.desktop.view
        if (selected is None or not any(a.ref == selected for a in current.scientific_results)
                or panel is not None and panel not in current.panels):
            return
        from .scientific_results import ScientificResultsWindow

        if self.result_window is None or not self.result_window.winfo_exists():
            self.result_window = ScientificResultsWindow(self.desktop, read_only=True)
        self.result_window.observe(current)
        self.result_window.select_ref(selected)
        self.result_window.lift()

    def show_panel_result(self, key, result, parent):
        view = self.desktop.view
        panel = next((panel for panel in view.panels if panel.id == key and result in panel.result_views), None)
        if panel is not None:
            refs = tuple(item.ref for item in view.scientific_results if item.ref.kind == result.artifact_kind)
            self._show_result(refs, result.title, parent, panel=panel)

    def observe(self, view):
        self._menus(view)
        panels = {panel.id: panel for panel in view.panels}
        if self.panel_widget is not None:
            widget = self.panel_widget
            panel = panels.get(widget.panel.id)
            actions = self._panel_actions(widget.panel.id)
            if panel != widget.panel or widget.actions != tuple((a.route, a.descriptor) for a in actions):
                self.close_panel(cancel=False)
                if panel is not None:
                    self.open_panel(panel.id)
            else:
                widget.sync(actions, view)
        if self.workspace_spec is not None:
            if self.workspace_spec not in view.workspaces or any(
                panels.get(widget.panel.id) != widget.panel or widget.actions != tuple(
                    (a.route, a.descriptor) for a in self._panel_actions(widget.panel.id)
                ) for widget in self.workspace_panels
            ):
                self.close_workspace(cancel=False)
            else:
                for widget in self.workspace_panels:
                    widget.sync(self._panel_actions(widget.panel.id), view)
        if self.result_window is not None and self.result_window.winfo_exists():
            self.result_window.observe(view)
        display = view.plugin_display
        if display is not None and display.job != self._event:
            self._event = display.job
            self.desktop.root.after_idle(lambda: self._display(display))

    def _display(self, event):
        if self.desktop.view.plugin_display != event:
            return
        for key in event.panel_ids:
            self.open_panel(key)
        self._show_result(event.artifacts, tr("Plugin result"), self.desktop.root)
