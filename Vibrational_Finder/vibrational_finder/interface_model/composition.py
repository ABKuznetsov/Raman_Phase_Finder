"""Compile the Raman desktop into a checked Scientific Core composition."""

from dataclasses import replace

from .commands import Command
from .desktop_commands import PLUGIN_MENUS
from .panels import RIGHT_TABS
from .standard import DesktopInterfaceSpec
from .workspace_actions import APPEARANCE, VISIBILITY, SET_PROJECT_NOTE


def build_plan(app, spec: DesktopInterfaceSpec, schemas):
    from scientific_core import SchemaRef
    from scientific_core.schema import SchemaDescriptor
    from scientific_core.ui_model import ComponentDescriptor, ComponentPort, PropertySpec, plot_component

    if sorted(tab.id for tab in spec.right_tabs) != sorted(tab.id for tab in RIGHT_TABS):
        raise ValueError("Unbound or missing Raman inspector tab")
    ui = app.composition
    selection = SchemaRef("raman.selection", 1)
    data = SchemaRef("raman.plot.series", 1)
    for schema, label in ((selection, "Focused Raman spectrum"), (data, "Raman plot channels")):
        app.schemas.register(SchemaDescriptor(schema, label, "json"))
    selected = ComponentPort("selection", "state", selection)
    ui.context(selected)
    ui.context(ComponentPort("traces", "data", data))

    def component(kind, *children, **ports):
        desc = ComponentDescriptor(
            kind, 1, renderer="none", min_children=len(children), max_children=len(children),
            allowed_children=tuple(dict.fromkeys(child.family for child in children)), **ports,
        )
        ui.register(desc)
        return desc

    def node(key, desc, **values):
        return dict(instance_id=key, type_id=desc.type_id, version=desc.version, **values)

    def view(key, desc, **values):
        bindings = {p.name: {"action": p.name, "event": p.name} for p in desc.actions}
        if any(port.name == selected.name and port.accepts(selected) for port in desc.inputs):
            bindings["selection"] = {"context": "selection"}
        return node(key, desc, bindings=bindings, **values)

    def ports(*commands):
        keys = dict.fromkeys(str(command) for command in commands if command)
        return {"actions": tuple(ComponentPort(k, "action", schemas[k]) for k in keys),
                "events": tuple(ComponentPort(k, "event", schemas[k]) for k in keys)}

    label = (PropertySpec("label", "str"),)
    menu_types = {item.id: component(f"menu.{item.id}", properties=label, **ports(
        *(entry.command for entry in item.entries), *PLUGIN_MENUS.get(item.id, ()),
    )) for item in spec.menus}
    menubar = component("menubar", *menu_types.values())
    toolbar = component("toolbar", **ports(
        *(b.command for b in (*spec.toolbar.buttons, *spec.toolbar.attached_buttons)), Command.PLUGIN_TOOL,
    ))
    tree = ports(
        VISIBILITY, SET_PROJECT_NOTE, spec.project_add_series.command, *(b.command for b in spec.project_order_buttons),
        Command.RENAME_ITEM, Command.DELETE_ITEM, Command.MOVE_TO_SERIES,
        Command.CANCEL_OPEN, Command.CANCEL_IMPORT, Command.PROJECT_PLUGINS,
    )
    tree["events"] += (ComponentPort("raman.spectrum.select", "event"),)
    tree = component("tree", inputs=(selected,), **tree)
    result_commands = (
        Command.RESULT_COLOR, Command.REMOVE_RESULT, Command.CLEAR_RESULTS,
        Command.SET_RESULT_VISIBLE, Command.EXPORT_REFERENCES,
    )
    plot = plot_component(data, selection)
    plot_ports = ports(
        APPEARANCE, Command.DISPLAY_MODE, Command.DISPLAY_OFFSET, *(b.command for b in spec.plot_controls.toggles),
        Command.EXPORT_FIGURE, Command.PLOT_SETTINGS, Command.FIT_PLOT, Command.CANDIDATE_PROFILE, Command.MARKERS_ONLY,
        *result_commands,
    )
    plot_ports["events"] += plot.events
    plot = replace(plot, renderer="none", **plot_ports)
    ui.register(plot)
    table = component("table", inputs=(selected,), properties=label, **ports(
        Command.SEARCH_CANDIDATES, Command.CANCEL_SEARCH, Command.PREVIEW_CANDIDATE,
        Command.ACCEPT_CANDIDATE, Command.EXPORT_REFERENCES,
    ))
    tab_types = {
        "elements": component("tab.elements", inputs=(selected,), properties=label, **ports(
            Command.SEARCH_CURRENT, Command.CLEAR_SEARCH, Command.TOGGLE_EXCLUSIONS,
            Command.REQUIRE_ELEMENT, Command.EXCLUDE_ELEMENT, Command.PAINT_ELEMENTS,
            *result_commands,
        )),
        "processing": component("tab.processing", inputs=(selected,), properties=label, **ports(
            *(b.command for b in spec.processing_history_buttons),
            Command.OPEN_SECTION, Command.CLOSE_SECTION, Command.PLUGIN_TOOL,
            Command.PREVIEW_PROCESSING, Command.APPLY_PROCESSING, Command.CANCEL_PROCESSING,
            Command.SAVE_PHASE_OUTPUT, Command.SET_PHASE_DISPLAY, Command.EXPORT_FIGURE,
            Command.ADD_BAND, Command.DELETE_BAND, Command.EDIT_BAND, Command.PEAK_SHAPE,
        )),
        "details": component("tab.details", inputs=(selected,), properties=label),
    }
    tabs = component("tabs", *tab_types.values(), inputs=(selected,))
    sizes = (PropertySpec("sizes", "weights"),)
    center = component("split_vertical", plot, table, properties=sizes)
    main = component("split_horizontal", tree, center, tabs, properties=sizes)
    root = component("column", menubar, toolbar, main)

    def split(key, desc, layout, panes):
        if (set(layout.pane_ids) != panes.keys() or len(layout.stretch) != len(panes)
                or any(type(n) is not int or n < 0 for n in layout.stretch)
                or any(type(n) is not int for n in layout.initial_sizes)):
            raise ValueError(f"Invalid Raman splitter: {key}")
        return node(key, desc, children=[panes[p] for p in layout.pane_ids],
                    properties={"sizes": list(layout.initial_sizes)})

    chart = view("plot", plot)
    chart["bindings"]["data"] = {"context": "traces"}
    tables = {item.id: item for item in spec.tables}
    spectra = split("spectra", center, spec.center_split, {
        "plot": chart, "candidates": view("candidates", table, properties={"label": tables["candidates"].label}),
    })
    inspector = view("analysis", tabs, children=[
        view(item.id, tab_types[item.id], properties={"label": item.label}) for item in spec.right_tabs
    ])
    workspace = split("workspace", main, spec.main_split, {
        "project": view("project", tree), "spectra": spectra, "analysis": inspector,
    })
    menus = node("menus", menubar, children=[
        view(f"menu.{item.id}", menu_types[item.id], properties={"label": item.label}) for item in spec.menus
    ])
    document = {"format": 1, "root": node("workbench", root, children=[
        menus, view("toolbar", toolbar), workspace,
    ])}
    return ui.validate(document)
