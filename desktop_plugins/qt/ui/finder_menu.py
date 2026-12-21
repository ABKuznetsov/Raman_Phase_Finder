"""Render the desktop menu descriptors and bind them to Qt handlers."""
from __future__ import annotations

import sys

from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QComboBox, QMenuBar, QWidgetAction

from vibrational_finder.ui.language import caption
from vibrational_finder.interface_model.commands import Command
from vibrational_finder.ui.fullscreen import FullscreenController


def build_finder_menu_bar(owner) -> QMenuBar:
    menu_bar = owner.menuBar()
    menu_bar.clear()
    descriptors = owner.presentation.menus
    menus = {descriptor.id: caption(menu_bar.addMenu(descriptor.label), descriptor.label_key, "setTitle") for descriptor in descriptors}

    invoke = owner.desktop_commands.invoke

    submenus = []
    for descriptor in descriptors:
        menu = menus[descriptor.id]
        for entry in descriptor.entries:
            if entry.command is None:
                menu.addSeparator()
            elif entry.command is Command.INTERFACE_SCALE:
                scale_menu = caption(menu.addMenu(entry.label), entry.label_key, "setTitle")
                submenus.append(scale_menu)
                owner.ui_scale_combo = combo = QComboBox()
                combo.setAccessibleName(entry.label)
                caption(combo, entry.tooltip, "setToolTip")
                for option in entry.options:
                    combo.addItem(option.label, option.value)
                for index, option in enumerate(entry.options):
                    if option.value == owner._ui_scale_percent:
                        combo.setCurrentIndex(index)
                        break
                combo.currentIndexChanged.connect(
                    lambda index: invoke("menu.view", Command.INTERFACE_SCALE, combo.itemData(index)) if index >= 0 else None
                )
                scale_action = QWidgetAction(scale_menu)
                scale_action.setDefaultWidget(combo)
                scale_menu.addAction(scale_action)
            elif entry.command is Command.FULLSCREEN:
                owner._fullscreen_controller = FullscreenController(owner, menu, label=entry.label, tooltip=entry.tooltip)
                caption(owner._fullscreen_controller.action, entry.label_key)
                caption(owner._fullscreen_controller.action, entry.tooltip, "setToolTip")
            else:
                action = caption(QAction(owner), entry.label_key)
                if entry.shortcut and sys.platform == "darwin":
                    action.setShortcut(QKeySequence("Ctrl+" + entry.shortcut))
                action.triggered.connect(owner.presentation.callback(f"menu.{descriptor.id}", entry.command))
                menu.addAction(action)
                if entry.command is Command.PLUGIN_MATCH:
                    action.setObjectName("pluginMatchAction")
                if entry.command is Command.CHECK_UPDATES:
                    owner.check_updates_action = action

    menu_bar._owned_menus = [*menus.values(), *submenus]
    owner._owned_menus = menu_bar._owned_menus
    owner._plugin_tools_parent_menu = menus["plugins"]
    owner._plugin_tools_menu = None
    owner._plugin_menu_items = ()
    owner._plugin_workspace_action = None
    owner._clear_plugin_overlays_action = None
    owner._finder_file_menu = menus["file"]
    owner._finder_tools_menu = menus["tools"]
    owner._plugin_analysis_menu_action = None
    owner._cancel_plugin_analysis_action = None
    return menu_bar


def set_plugin_menu_actions(owner, actions, invoke) -> None:
    items = tuple(actions)
    if owner._plugin_menu_items == items:
        return
    owner._plugin_menu_items = items
    menu = owner._plugin_tools_menu
    if not items:
        if menu is not None:
            owner._plugin_tools_parent_menu.removeAction(menu.menuAction())
            owner._plugin_tools_menu = None
            menu.deleteLater()
        return
    if menu is None:
        menu = owner._plugin_tools_menu = caption(owner._plugin_tools_parent_menu.addMenu("Plugin tools"), "Plugin tools", "setTitle")
    menu.clear()
    for id, label in items:
        action = menu.addAction(label.replace("&", "&&"))
        action.setData(id)
        action.triggered.connect(lambda _checked=False, tool_id=id: invoke(tool_id))


def add_plugin_data_export_action(owner) -> None:
    action = caption(owner._finder_file_menu.addAction("Export spectrum with plugin…"), "Export spectrum with plugin…")
    action.triggered.connect(lambda: owner.desktop_commands.invoke("menu.file", Command.PLUGIN_EXPORT))


def set_plugin_analysis_actions(owner, *, available: bool, running: bool) -> None:
    menu = owner._finder_tools_menu
    for wanted, key, label, command in (
        (available, "_plugin_analysis_menu_action", "Plugin analysis preview…", Command.PLUGIN_ANALYSIS),
        (running, "_cancel_plugin_analysis_action", "Cancel plugin analysis", Command.CANCEL_PLUGIN_ANALYSIS),
    ):
        action = getattr(owner, key)
        if wanted and action is None:
            action = caption(menu.addAction(label), label)
            action.triggered.connect(lambda _checked=False, cmd=command: owner.desktop_commands.invoke("menu.tools", cmd))
            setattr(owner, key, action)
        elif not wanted and action is not None:
            menu.removeAction(action)
            setattr(owner, key, None)
            action.deleteLater()
    if owner._plugin_analysis_menu_action is not None:
        owner._plugin_analysis_menu_action.setEnabled(not running)


def set_plugin_workspaces_available(owner, available: bool) -> None:
    action = owner._plugin_workspace_action
    parent = owner._plugin_tools_parent_menu
    if available and action is None:
        action = caption(parent.addAction("Plugin workspaces…"), "Plugin workspaces…")
        action.triggered.connect(lambda: owner.desktop_commands.invoke("menu.plugins", Command.PLUGIN_WORKSPACE))
        owner._plugin_workspace_action = action
    elif not available and action is not None:
        parent.removeAction(action)
        owner._plugin_workspace_action = None
        action.deleteLater()


def set_plugin_overlay_cleanup_available(owner, available: bool) -> None:
    action = owner._clear_plugin_overlays_action
    parent = owner._plugin_tools_parent_menu
    if available and action is None:
        action = caption(parent.addAction("Clear plugin overlays"), "Clear plugin overlays")
        action.triggered.connect(lambda: owner.desktop_commands.invoke("menu.plugins", Command.CLEAR_OVERLAYS))
        owner._clear_plugin_overlays_action = action
    elif not available and action is not None:
        parent.removeAction(action)
        owner._clear_plugin_overlays_action = None
        action.deleteLater()
