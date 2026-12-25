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


def panel_caption(data):
    from .language import current_language, tr
    return data.caption_ru if data.caption_ru and current_language() == "ru" else tr(data.caption)


def panel_rows(data):
    from .language import current_language
    return data.rows_ru if data.rows_ru and current_language() == "ru" else data.rows


def panel_detail(data, index):
    from .language import current_language
    if data is None or index < 0:
        return ""
    details = data.details_ru if data.details_ru and current_language() == "ru" else data.details
    return details[index] if index < len(details) else ""


ROW_HIGHLIGHT = "#d52d55"


def panel_reference(table):
    """Always edit an independent copy of the complete result, including hidden rows."""
    from vibrational_finder.services.reference_card_io import decode_reference_json
    return decode_reference_json(table.reference_json.encode("utf-8"), strict=True)


def export_panel_reference(table, filename):
    from pathlib import Path
    from vibrational_finder.services.reference_card_io import write_reference_card
    path = Path(filename)
    if path.suffix and path.suffix.lower() != ".rref":
        raise ValueError("Use the .rref file extension.")
    # The save dialog only confirms overwrites for the exact path it returned.
    return write_reference_card(path, panel_reference(table), overwrite=bool(path.suffix))


def plot_label_text(label, settings):
    """Keep the two plot menu switches independent and preserve ordinary annotations."""
    from .language import current_language
    if not label.mode:
        return label.text
    mode = label.text if settings.layer_reference_mode_labels_visible else ""
    assignment = ""
    if settings.layer_reference_assignment_labels_visible:
        assignment = label.assignment_ru if label.assignment_ru and current_language() == "ru" else label.assignment
    return "\n".join(filter(None, (mode, assignment)))


def filtered_panel_rows(table, hide_weak, current):
    """Always return original row indices, including for the click targets."""
    hidden = frozenset(table.low_area_rows) if hide_weak else frozenset()
    if current in hidden or not 0 <= current < len(table.rows):
        current = next((i for i in range(len(table.rows)) if i not in hidden), -1)
    return hidden, current


class PlotTableSelection:
    """View-only selection attached to one immutable plugin result."""

    def __init__(self, table):
        self.table = table
        self.index = -1
        self.hidden = frozenset()
        self._last_hit = ()

    @property
    def point(self):
        return self.table.plot_points[self.index] if self.index >= 0 else None

    def select(self, index, hidden=frozenset()):
        self.hidden = hidden
        if index in hidden or not 0 <= index < len(self.table.plot_points):
            self.index = -1
            self._last_hit = ()
            return False
        if index != self.index:
            self.index = index
            self._last_hit = ()
        return True

    def candidates(self, x, y, project, label_at=None):
        """Pick in display pixels, using full precision even for rounded table cells.

        Repeated clicks cycle coincident partners. Nearby but distinct modes
        remain individually addressable as the user zooms.
        """
        best, indices = float("inf"), []
        for i, point in enumerate(self.table.plot_points):
            if i in self.hidden:
                continue
            px, py = project(point.x, point.y)
            dx = abs(px - x)
            if label_at is not None and point.label_index == label_at:
                distance = -1.
            elif py is None:
                if dx > 6:
                    continue
                distance = dx * dx
            else:
                dy = abs(py - y)
                if dx > 10 or dy > 12:
                    continue
                distance = dx * dx + dy * dy
            if distance < best:
                best, indices = distance, [i]
            elif distance == best:
                indices.append(i)
        return indices

    def pick(self, indices):
        if not indices:
            self._last_hit = ()
            return None
        if self._last_hit == tuple(indices) and self.index in indices:
            self.index = indices[(indices.index(self.index) + 1) % len(indices)]
        else:
            self.index = indices[0]
        self._last_hit = tuple(indices)
        return self.index
