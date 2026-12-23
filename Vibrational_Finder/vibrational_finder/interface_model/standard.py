"""One inspectable description of the standard desktop workspace."""

from dataclasses import dataclass, replace

from .map_screen import MAP_SCREEN, MapScreenSpec, adapt_maps
from .menus import MENUS, MenuDescriptor
from .panels import ACCEPTED, CANDIDATES, CENTER_SPLIT, MAIN_SPLIT, RIGHT_TABS, SplitSpec, TabSpec, TableSpec
from .plot_appearance import PLOT_APPEARANCE, PlotAppearanceSpec
from .plot_controls import PHASE_DISPLAY, PLOT_CONTROLS, PhaseDisplaySpec, PlotControlSpec
from .processing import (
    PROCESSING_HISTORY_BUTTONS, PROCESSING_SECTIONS, PROCESSING_UNAVAILABLE_HINT,
    PROJECT_ADD_SERIES_BUTTON, PROJECT_ORDER_BUTTONS, PROJECT_ORDER_LABEL, PanelButtonSpec, ProcessingSectionSpec,
)
from .toolbar import TOOLBAR, ToolbarSpec


@dataclass(frozen=True, slots=True)
class DesktopInterfaceSpec:
    menus: tuple[MenuDescriptor, ...]
    toolbar: ToolbarSpec
    main_split: SplitSpec
    center_split: SplitSpec
    right_tabs: tuple[TabSpec, ...]
    tables: tuple[TableSpec, ...]
    plot_controls: PlotControlSpec
    processing_sections: tuple[ProcessingSectionSpec, ...]
    processing_history_buttons: tuple[PanelButtonSpec, ...]
    processing_unavailable_hint: str
    project_add_series: PanelButtonSpec
    project_order_label: str
    project_order_buttons: tuple[PanelButtonSpec, ...]
    phase_display: PhaseDisplaySpec = PHASE_DISPLAY
    maps: MapScreenSpec = MAP_SCREEN
    plot_appearance: PlotAppearanceSpec = PLOT_APPEARANCE

    def for_frontend(self, capabilities):
        maps = adapt_maps(self.maps, capabilities)
        return self if maps is self.maps else replace(self, maps=maps)


STANDARD_INTERFACE = DesktopInterfaceSpec(
    menus=MENUS,
    toolbar=TOOLBAR,
    main_split=MAIN_SPLIT,
    center_split=CENTER_SPLIT,
    right_tabs=RIGHT_TABS,
    tables=(CANDIDATES, ACCEPTED),
    plot_controls=PLOT_CONTROLS,
    processing_sections=PROCESSING_SECTIONS,
    processing_history_buttons=PROCESSING_HISTORY_BUTTONS,
    processing_unavailable_hint=PROCESSING_UNAVAILABLE_HINT,
    project_add_series=PROJECT_ADD_SERIES_BUTTON,
    project_order_label=PROJECT_ORDER_LABEL,
    project_order_buttons=PROJECT_ORDER_BUTTONS,
)
