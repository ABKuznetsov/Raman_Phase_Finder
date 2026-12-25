"""Native dialogs are provided by the renderer. Command policy is shared."""
from vibrational_finder.interface_model.commands import Command
from vibrational_finder.interface_model.phases import SEARCH_BUTTONS
from vibrational_finder.interface_model.presentation import ClientAction, DesktopPresentation
from vibrational_finder.plugin_api.frontend import (
    SAVE_PROJECT, UNDO_IMPORT, IMPORT_REFERENCE, LIST_REFERENCE_FORMATS, SEARCH_REFERENCES,
    RUN_BAND_SEARCH, LIST_MATCH_METHODS, LIST_REFERENCE_SOURCES, SET_PHASE_SEARCH_OPTIONS, CREATE_REFERENCE,
)


def present_frontend(spec, client):
    """Adapt any FrontendHost client to the standard menu/toolbar renderer."""
    bindings = {
        Command.UNDO_PROJECT: lambda: client.submit(Command.UNDO_PROJECT),
        Command.REDO_PROJECT: lambda: client.submit(Command.REDO_PROJECT),
        Command.PROJECT_NEW: lambda: client.submit(Command.PROJECT_NEW),
        Command.PROJECT_OPEN: client.open_project,
        Command.PROJECT_SAVE: client.save_project,
        Command.PROJECT_SAVE_AS: lambda: client.save_project(save_as=True),
        Command.IMPORT_SPECTRUM: client.import_spectrum,
        Command.ADD_REFERENCE: client.import_card,
        **{b.command: lambda cmd=b.command: client.submit(cmd) for b in spec.processing_history_buttons},
        Command.BAND_SEARCH: client.band_search,
        Command.FIT_PLOT: client.fit_plot,
        Command.MANAGE_PLUGINS: client.plugins,
        Command.DESKTOP_INTERFACE: client.settings,
        Command.INTERFACE_SCALE: client.settings,
        Command.FULLSCREEN: client.fullscreen,
        Command.SHOW_ACCEPTED: lambda: client.show_tab("elements"),
        Command.SHOW_PROCESSING: lambda: client.show_tab("processing"),
        ClientAction.SAVE_AS: lambda: client.save_project(save_as=True),
        ClientAction.UNDO_IMPORT: lambda: client.submit(UNDO_IMPORT),
        ClientAction.IMPORT_CARD: client.import_card,
        ClientAction.EXPORT_CARD: client.export_card,
        ClientAction.CLOSE: client.close,
        **{b.command: lambda action=b.command: client.phase_search(action) for b in SEARCH_BUTTONS},
    }
    needs = {
        Command.PROJECT_SAVE_AS: {SAVE_PROJECT},
        ClientAction.SAVE_AS: {SAVE_PROJECT},
        ClientAction.UNDO_IMPORT: {UNDO_IMPORT},
        ClientAction.IMPORT_CARD: {LIST_REFERENCE_FORMATS, IMPORT_REFERENCE},
        Command.ADD_REFERENCE: {LIST_REFERENCE_FORMATS, IMPORT_REFERENCE},
        Command.MANAGE_DATABASES: {LIST_REFERENCE_SOURCES},
        ClientAction.EXPORT_CARD: {LIST_REFERENCE_FORMATS, SEARCH_REFERENCES},
        Command.BAND_SEARCH: {RUN_BAND_SEARCH},
    }
    local = {Command.FIT_PLOT, Command.MANAGE_PLUGINS, Command.DESKTOP_INTERFACE,
             Command.INTERFACE_SCALE, ClientAction.CLOSE, Command.FULLSCREEN, Command.SHOW_ACCEPTED,
             Command.SHOW_PROCESSING, Command.SPECTRAL_SETTINGS}
    if hasattr(client, "open_project_version"):
        bindings[Command.PROJECT_HISTORY] = client.open_project_version
        needs[Command.PROJECT_HISTORY] = {Command.PROJECT_OPEN}
    if hasattr(client, "raman_maps") and hasattr(client.host, "begin_map_workspace"):
        bindings[Command.RAMAN_MAPS] = client.raman_maps
        needs[Command.RAMAN_MAPS] = {Command.IMPORT_SPECTRUM}
    if hasattr(client, "toggle_layout"):
        bindings[Command.EDIT_LAYOUT] = client.toggle_layout
        local.add(Command.EDIT_LAYOUT)
    if hasattr(client, "databases"):
        bindings[Command.MANAGE_DATABASES] = client.databases
    if hasattr(client, "reference_library"):
        bindings[Command.ADD_REFERENCE] = lambda: client.reference_library(create=True)
        needs[Command.ADD_REFERENCE] = {CREATE_REFERENCE}
    if hasattr(client, "scientific_results"):
        bindings[Command.SCIENTIFIC_RESULTS] = client.scientific_results
        needs[Command.SCIENTIFIC_RESULTS] = {SAVE_PROJECT}
    if hasattr(client, "export_figure"):
        bindings[Command.EXPORT_FIGURE] = client.export_figure
        local.add(Command.EXPORT_FIGURE)
    if hasattr(client, "plot_settings"):
        bindings[Command.PLOT_SETTINGS] = client.plot_settings
        local.add(Command.PLOT_SETTINGS)
    if hasattr(client, "import_folder"):
        bindings[Command.IMPORT_FOLDER] = client.import_folder
    if hasattr(client, "plugin_match"):
        bindings[Command.PLUGIN_MATCH] = client.plugin_match
        needs[Command.PLUGIN_MATCH] = {LIST_MATCH_METHODS}
    if hasattr(client, "phase_search_settings"):
        bindings[Command.SEARCH_SETTINGS] = client.phase_search_settings
        needs[Command.SEARCH_SETTINGS] = {SET_PHASE_SEARCH_OPTIONS}
    if hasattr(client, "manage_instruments"):
        bindings[Command.INSTRUMENTS] = client.manage_instruments
        bindings[Command.SPECTRAL_SETTINGS] = client.manage_instruments
        local.add(Command.INSTRUMENTS)
    if hasattr(client, "check_updates"):
        bindings[Command.CHECK_UPDATES] = client.check_updates
        local.add(Command.CHECK_UPDATES)
    if hasattr(client, "show_help"):
        from vibrational_finder.interface_model.learning import HELP_PAGES
        for command, page in HELP_PAGES.items():
            bindings[command] = lambda page=page: client.show_help(page)
            local.add(command)
    if hasattr(client, "context_help"):
        bindings[Command.CONTEXT_HELP] = client.context_help
        local.add(Command.CONTEXT_HELP)

    def enabled(key):
        actions = client.active_actions
        return key in local or needs.get(key, {key}) <= actions

    return DesktopPresentation(spec, lambda source, key: bindings[key](),
                               supported=bindings, enabled=enabled)
