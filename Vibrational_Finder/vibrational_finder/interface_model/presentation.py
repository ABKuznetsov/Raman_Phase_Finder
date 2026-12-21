"""One projection of desktop structure, command placement and live state for renderers."""
from __future__ import annotations

from collections.abc import Callable, Collection
from enum import StrEnum

from .commands import Command
from .menus import MenuEntry
from .standard import DesktopInterfaceSpec


class ClientAction(StrEnum):
    """Native file/dialog actions offered by frontend hosts, not Core edits."""
    SAVE_AS = "client.save-as"
    UNDO_IMPORT = "client.undo-import"
    IMPORT_CARD = "client.import-card"
    EXPORT_CARD = "client.export-card"
    CLOSE = "client.close"


_FILE_ACTIONS = (
    MenuEntry(ClientAction.SAVE_AS, "Save project as…"),
    MenuEntry(ClientAction.UNDO_IMPORT, "Undo import"),
    MenuEntry(ClientAction.IMPORT_CARD, "Import reference card…"),
    MenuEntry(ClientAction.EXPORT_CARD, "Export User Library card…"),
    MenuEntry(ClientAction.CLOSE, "Close"),
)


class DesktopPresentation:
    """Bind the compiled interface once, before creating any native widgets.

    Hosts supply operations, never placements. Missing capabilities disable
    controls, never remove them. Check the guard even on an already open menu.
    """

    def __init__(self, spec: DesktopInterfaceSpec, invoke: Callable, *,
                 supported: Collection[str] | None = None, enabled: Callable[[str], bool] = lambda _: True):
        self.spec = spec
        self.tabs = spec.right_tabs
        self.tables = {t.id: t for t in spec.tables}
        self.splits = {"workspace": spec.main_split, "spectra": spec.center_split}
        self._invoke = invoke
        self._enabled = enabled

        self._supported = None if supported is None else frozenset(supported)
        self.menus = spec.menus
        self.buttons = spec.toolbar.buttons
        self.toolbar = self.buttons + spec.toolbar.attached_buttons
        by_id = {b.id: b for b in self.toolbar}
        self.groups = tuple(tuple(by_id[k] for k in group) for group in spec.toolbar.groups)
        self.client_actions = tuple(entry for entry in _FILE_ACTIONS if self.supports(entry.command))
        self._routes = {"toolbar": {b.command for b in self.toolbar},
                        "client": {e.command for e in self.client_actions}}
        for menu in self.menus:
            self._routes["menu." + menu.id] = {e.command for e in menu.entries if e.command}

    def supports(self, command):
        return isinstance(command, Command) if self._supported is None else command in self._supported

    def enabled(self, command):
        return self.supports(command) and self._enabled(command)

    def callback(self, source, command):
        if command not in self._routes.get(source, ()):
            raise ValueError(f"No desktop control for {source}: {command}")

        def activate(*_widget_event):
            if self.enabled(command):
                return self._invoke(source, command)
        return activate
