"""Shared descriptions and routing for the host's declarative plugin views."""

from dataclasses import dataclass, replace

from vibrational_finder.plugin_api.frontend import PluginActionRoute, PluginActionView
from vibrational_finder.plugin_api.ui import MenuDescriptor, PanelDescriptor, PanelResultView, WorkspaceDescriptor


HOST_VIEWS = {
    "scientific-results": "Scientific results…",
    "processing": "Show Processing",
}
MENU_TARGETS = ("toolbar.search", "menu.plugins")
PROCESSING_TARGET = "sidebar.processing"


@dataclass(frozen=True, slots=True)
class PluginCatalog:
    menus: tuple[MenuDescriptor, ...] = ()
    panels: tuple[PanelDescriptor, ...] = ()
    workspaces: tuple[WorkspaceDescriptor, ...] = ()
    actions: tuple[PluginActionView, ...] = ()


def panel_result_views(panel):
    if not isinstance(panel.result_views, tuple):
        return ()
    return tuple(
        replace(item, title=item.title[:256] or "View saved result") for item in panel.result_views[:12]
        if isinstance(item, PanelResultView) and item.renderer in ("summary", "table", "plot")
        and isinstance(item.title, str) and isinstance(item.artifact_kind, str)
    )


def plugin_catalog(dispatcher, context=None):
    """Project only approved declarations. No action callback is run here."""
    menus = []
    actions = []

    def add(action, *, target=None, panel_id=None):
        enabled = True
        if context is not None:
            try:
                authorization = dispatcher.authorize(action.method, target=target, panel_id=panel_id)
                dispatcher.require_context(authorization, action.descriptor.availability, context)
            except (OSError, ValueError, RecursionError):
                enabled = False
        actions.append(PluginActionView(
            PluginActionRoute(action.method, target=target, panel_id=panel_id), action.descriptor, enabled,
        ))

    for target in MENU_TARGETS:
        placed = dispatcher.placed_actions(target)
        if placed:
            menus.append(MenuDescriptor(f"raman.{target}", target, tuple(item.descriptor.id for item in placed)))
        for item in placed:
            add(item, target=target)
    panels = tuple(replace(panel, result_views=panel_result_views(panel)) for panel in dispatcher.panels())
    for panel in panels:
        for item in dispatcher.panel_actions(panel.id):
            add(item, panel_id=panel.id)
    return PluginCatalog(tuple(menus), panels, dispatcher.workspaces(), tuple(actions))


def workspace_choices(workspaces):
    return {f"{workspace.title} [{workspace.id}]": workspace for workspace in workspaces}


def panel_actions(actions, panel_id):
    return tuple(action for action in actions if action.route.panel_id == panel_id)
