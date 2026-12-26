"""Analysis controls projected from the same descriptions as the Qt workspace."""
from vibrational_finder.plugin_api.frontend import ACCEPT_PHASE, DECONVOLVE, REMOVE_PHASE, RUN_GAIN, RUN_MATCH, STOP_GAIN
from vibrational_finder.plugin_api.frontend import PEAK_SHAPE, REFRESH_METHODS, SAVE_PHASE_OUTPUT, SET_PHASE_DISPLAY
from vibrational_finder.plugin_api.frontend import CANCEL_PHASE_SEARCH, SET_PHASE_SEARCH_OPTIONS
from vibrational_finder.plugin_api.ui import ActionAvailability, ActionDescriptor

from .panels import ACCEPTED, CANDIDATES
from .standard import STANDARD_INTERFACE

SEARCH_BUTTONS = tuple(button for button in STANDARD_INTERFACE.toolbar.buttons
                       if button.command in (RUN_MATCH, RUN_GAIN))
FIT_SECTION = next(s for s in STANDARD_INTERFACE.processing_sections if s.key == "phase_deconvolution")
_REQUIRED = ActionAvailability(requires_project=True, requires_spectrum=True)
PHASE_ACTIONS = {
    **{b.command.value: ActionDescriptor(b.command.value, b.label_key, _REQUIRED) for b in SEARCH_BUTTONS},
    STOP_GAIN: ActionDescriptor(STOP_GAIN, "Stop Gain", _REQUIRED),
    ACCEPT_PHASE: ActionDescriptor(ACCEPT_PHASE, "Accept phase", _REQUIRED),
    REMOVE_PHASE: ActionDescriptor(REMOVE_PHASE, "Remove phase", _REQUIRED),
    DECONVOLVE: ActionDescriptor(DECONVOLVE, FIT_SECTION.title_key, _REQUIRED),
    PEAK_SHAPE: ActionDescriptor(PEAK_SHAPE, "Peak shape", _REQUIRED),
    SET_PHASE_DISPLAY: ActionDescriptor(SET_PHASE_DISPLAY, "Phase display", _REQUIRED),
    SAVE_PHASE_OUTPUT: ActionDescriptor(SAVE_PHASE_OUTPUT, "Save spectrum", _REQUIRED),
    REFRESH_METHODS: ActionDescriptor(REFRESH_METHODS, "Refresh methods", _REQUIRED),
    SET_PHASE_SEARCH_OPTIONS: ActionDescriptor(SET_PHASE_SEARCH_OPTIONS, "Search settings", _REQUIRED),
    CANCEL_PHASE_SEARCH: ActionDescriptor(CANCEL_PHASE_SEARCH, "Cancel search", _REQUIRED),
}
