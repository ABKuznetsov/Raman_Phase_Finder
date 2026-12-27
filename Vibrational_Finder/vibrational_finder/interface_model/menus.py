"""Labels and ordering of the built-in desktop menus."""

from __future__ import annotations

from dataclasses import dataclass

from .language import Labelled

from .commands import Command


@dataclass(frozen=True, slots=True)
class MenuOption:
    value: int
    label: str


@dataclass(frozen=True, slots=True)
class MenuEntry(Labelled):
    """A command, a separator (no command), or a command with selectable options."""

    command: Command | None
    label_key: str = ""
    options: tuple[MenuOption, ...] = ()
    tooltip: str = ""
    shortcut: str = ""


@dataclass(frozen=True, slots=True)
class MenuDescriptor(Labelled):
    id: str
    label_key: str
    entries: tuple[MenuEntry, ...]


INTERFACE_SCALE_PERCENTAGES = (75, 85, 100, 115, 125, 150)
FULLSCREEN_ENTRY = MenuEntry(
    Command.FULLSCREEN, "Full screen",
    tooltip="Fill the screen without the window frame. Press Esc to return.",
)


MENUS = (
    MenuDescriptor("file", "File", (
        MenuEntry(Command.PROJECT_NEW, "New project", shortcut="N"),
        MenuEntry(Command.PROJECT_OPEN, "Open project…", shortcut="O"),
        MenuEntry(Command.PROJECT_HISTORY, "Open project version…"),
        MenuEntry(Command.PROJECT_SAVE, "Save project", shortcut="S"),
        MenuEntry(Command.PROJECT_SAVE_AS, "Save project as…", shortcut="Shift+S"),
        MenuEntry(Command.IMPORT_SPECTRUM, "Import data…", shortcut="I"),
        MenuEntry(Command.RAMAN_MAPS, "Raman maps (2D/3D)…"),
        MenuEntry(Command.IMPORT_FOLDER, "Import folder…"),
        MenuEntry(Command.EXPORT_FIGURE, "Export publication figure…"),
    )),
    MenuDescriptor("edit", "Edit", (
        MenuEntry(Command.UNDO_PROJECT, "Undo project edit", shortcut="Z"),
        MenuEntry(Command.REDO_PROJECT, "Redo project edit", shortcut="Shift+Z"),
        MenuEntry(None),
        MenuEntry(Command.UNDO_PROCESSING, "Undo processing"),
        MenuEntry(Command.REDO_PROCESSING, "Redo processing"),
        MenuEntry(Command.RESET_PROCESSING, "Reset processing"),
    )),
    MenuDescriptor("view", "View", (
        MenuEntry(Command.FIT_PLOT, "Fit plot", shortcut="0"),
        MenuEntry(Command.PLOT_SETTINGS, "Plot settings…"),
        MenuEntry(Command.EDIT_LAYOUT, "Edit layout"),
        MenuEntry(
            Command.INTERFACE_SCALE, "Interface scale",
            tuple(MenuOption(value, f"UI {value}%") for value in INTERFACE_SCALE_PERCENTAGES),
            tooltip="Adjust control size without changing spectroscopy data",
        ),
        MenuEntry(None),
        FULLSCREEN_ENTRY,
    )),
    MenuDescriptor("instrument", "Instrument", (
        MenuEntry(Command.INSTRUMENTS, "Instrument settings…"),
    )),
    MenuDescriptor("spectrum", "Spectrum", (
        MenuEntry(Command.SHOW_PROCESSING, "Processing"),
    )),
    MenuDescriptor("bands", "Bands", (
        MenuEntry(Command.BAND_SEARCH, "Band search"),
    )),
    MenuDescriptor("search", "Search", (
        MenuEntry(Command.IDENTIFY, "Identify compounds"),
        MenuEntry(Command.PLUGIN_MATCH, "Plugin Match…"),
        MenuEntry(Command.NEXT_COMPONENT, "Next component"),
    )),
    MenuDescriptor("entries", "Entries", (
        MenuEntry(Command.SHOW_ACCEPTED, "Accepted results"),
    )),
    MenuDescriptor("database", "Database", (
        MenuEntry(Command.MANAGE_DATABASES, "Manage databases…"),
        MenuEntry(Command.ADD_REFERENCE, "Add reference…"),
    )),
    MenuDescriptor("plugins", "Plugins", (
        MenuEntry(Command.MANAGE_PLUGINS, "Manage plugins…"),
    )),
    MenuDescriptor("tools", "Tools", (
        MenuEntry(Command.SCIENTIFIC_RESULTS, "Scientific results…"),
        MenuEntry(Command.EXPORT_FIGURE, "Export figure…"),
    )),
    MenuDescriptor("experimental", "Experimental", (
        MenuEntry(Command.NEXT_COMPONENT, "Residual component search"),
    )),
    MenuDescriptor("settings", "Settings", (
        MenuEntry(Command.DESKTOP_INTERFACE, "Program settings…", shortcut=","),
    )),
    MenuDescriptor("help", "Help", (
        MenuEntry(Command.LEARN_FINDER, "Learn Finder"),
        MenuEntry(Command.DATABASE_GUIDE, "Databases and search"),
        MenuEntry(Command.EXPLAIN_RESULT, "How was this result obtained?"),
        MenuEntry(Command.QUICK_HELP, "Quick reference"),
        MenuEntry(Command.SHOW_HELP, "Manual"),
        MenuEntry(Command.DEMO, "Open example project"),
        MenuEntry(Command.OFFLINE_HELP, "Security and offline use"),
        MenuEntry(Command.CHECK_UPDATES, "Check for updates…"),
    )),
)
