"""Finder top toolbar commands and responsive layout, without a widget toolkit."""

from __future__ import annotations

from dataclasses import dataclass

from .language import Labelled

from .commands import Command


@dataclass(frozen=True, slots=True)
class ToolbarButtonSpec(Labelled):
    id: str
    command: Command | None
    icon: str
    label_key: str
    tooltip: str
    object_name: str
    accessible_name: str
    checkable: bool = False
    mode: str | None = None
    icon_only: bool = False
    initially_hidden: bool = False
    rename_on_attach: bool = False


@dataclass(frozen=True, slots=True)
class ToolbarSpec:
    buttons: tuple[ToolbarButtonSpec, ...]
    more_button: ToolbarButtonSpec
    attached_buttons: tuple[ToolbarButtonSpec, ...]
    groups: tuple[tuple[str, ...], ...]
    stretch_before_group: int
    attachment_group: int
    compact: tuple[str, ...]
    secondary: tuple[str, ...]
    fallback: tuple[str, ...]
    overflow_icon_only: tuple[str, ...]
    search_modes: tuple[str, ...] = ("search", "auto", "bands")
    height: int = 56
    margins: tuple[int, int, int, int] = (8, 6, 8, 6)
    spacing: int = 8
    group_margins: tuple[int, int, int, int] = (3, 3, 3, 3)
    group_spacing: int = 2
    icon_size: int = 20
    button_height: int = 34

    @property
    def overflow_order(self) -> tuple[str, ...]:
        return tuple(button.id for button in (*self.buttons, *self.attached_buttons))


def _button(
    id: str, command: Command | None, label: str, tooltip: str, *,
    mode: str | None = None, icon_only: bool = False, initially_hidden: bool = False,
) -> ToolbarButtonSpec:
    return ToolbarButtonSpec(
        id, command, id, label, f"{label}\n{tooltip}", f"command_{id}", label,
        checkable=mode is not None, mode=mode, icon_only=icon_only, initially_hidden=initially_hidden,
    )


TOOLBAR = ToolbarSpec(
    buttons=(
        _button("new", Command.PROJECT_NEW, "New project", "Create a project"),
        _button("open", Command.PROJECT_OPEN, "Open project", "Open a Raman project (.rpff or .scp)"),
        _button("save", Command.PROJECT_SAVE, "Save", "Save the current project"),
        _button("import", Command.IMPORT_SPECTRUM, "Import data", "Import Raman spectra"),
        _button("reference", Command.ADD_REFERENCE, "Add reference", "Create a reference card in User Library"),
        _button("bands", Command.BAND_SEARCH, "Band search", "Detect and edit bands in the active spectrum", mode="bands"),
        _button("match", Command.IDENTIFY, "Identify compounds", "Find matching reference spectra", mode="auto"),
        _button("match_settings", Command.SEARCH_SETTINGS, "Search settings",
                "Choose bands for Match and configure search ranking", icon_only=True),
        _button("residual", Command.NEXT_COMPONENT, "Next component", "Search unexplained bands", initially_hidden=True),
        _button("export", Command.EXPORT_FIGURE, "Export", "Export PNG, JPEG, layered SVG or vector PDF",
                initially_hidden=True),
        _button("reset", Command.RESET_PROCESSING, "Reset processing", "Restore the active spectrum"),
        _button("fit", Command.FIT_PLOT, "Fit plot", "Fit the full spectrum in the plot"),
        _button("database", Command.MANAGE_DATABASES, "Manage databases", "Manage spectroscopy sources"),
        _button("plugins", Command.MANAGE_PLUGINS, "Manage plugins", "Install and manage Raman plugins"),
        _button("plot", Command.PLOT_SETTINGS, "Plot settings", "Configure plot appearance"),
        _button("instrument", Command.SPECTRAL_SETTINGS, "Spectral settings", "Configure spectrum settings"),
    ),
    more_button=_button("more", None, "More", "More commands", initially_hidden=True),
    attached_buttons=(
        ToolbarButtonSpec(
            "layout", Command.EDIT_LAYOUT, "layout", "Edit layout",
            "On: move and resize panels and table columns. Off: save and lock the layout.",
            "editLayoutButton", "Edit layout", checkable=True,
        ),
        ToolbarButtonSpec(
            "help", Command.CONTEXT_HELP, "help", "Help", "Click a control to explain it without running its command",
            "contextHelpButton", "Context help", checkable=True, rename_on_attach=True,
        ),
    ),
    groups=(
        ("new", "open", "save", "import", "reference"),
        ("match", "match_settings", "bands", "reset", "fit"),
        ("database", "plugins", "plot", "instrument"),
    ),
    stretch_before_group=2,
    attachment_group=2,
    compact=("new", "open", "save", "reset", "fit", "plugins"),
    secondary=("new", "open", "save", "reset", "fit", "plot"),
    fallback=("import", "reference", "bands", "database", "instrument", "layout", "help"),
    overflow_icon_only=("import", "reference"),
)
