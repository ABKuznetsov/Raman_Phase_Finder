from __future__ import annotations

from PySide6.QtCore import QTimer, QEvent, QSize, Signal, Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLayout, QMenu, QSizePolicy, QToolButton, QWidget

from vibrational_finder.ui.language import caption, watch
from vibrational_finder.interface_model.commands import Command
from vibrational_finder.interface_model import STANDARD_INTERFACE
from vibrational_finder.interface_model.presentation import DesktopPresentation
from vibrational_finder.interface_model.toolbar import ToolbarButtonSpec
from vibrational_finder.ui.theme import (
    BRAND_ACCENT,
    BRAND_ACCENT_BORDER,
    BRAND_BANDS,
    IR_RAMAN_BRAND_CRIMSON,
    colored_hover_background,
    is_dark_theme,
    theme_colors,
)
from vibrational_finder.ui.toolbar_icons import toolbar_icon


class FinderTopToolbar(QWidget):
    newProjectRequested = Signal()
    openProjectRequested = Signal()
    saveProjectRequested = Signal()
    importRequested = Signal()
    addReferenceRequested = Signal()
    detectBandsRequested = Signal()
    matchRequested = Signal()
    matchSettingsRequested = Signal()
    residualSearchRequested = Signal()
    exportRequested = Signal()
    plotSettingsRequested = Signal()
    databaseRequested = Signal()
    pluginsRequested = Signal()
    resetProcessingRequested = Signal()
    fitPlotRequested = Signal()
    spectralSettingsRequested = Signal()

    def __init__(self, parent: QWidget | None = None, *, presentation: DesktopPresentation | None = None) -> None:
        super().__init__(parent)
        self.presentation = presentation or DesktopPresentation(STANDARD_INTERFACE, lambda *_: None)
        self._spec = self.presentation.spec.toolbar
        self.setObjectName("finderTopToolBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedHeight(self._spec.height)
        self._applying_style = False
        self._theme_override: bool | None = None
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._buttons: list[QToolButton] = []
        self._button_widgets: dict[str, QToolButton] = {}
        layout = QHBoxLayout(self)
        layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        layout.setContentsMargins(*self._spec.margins)
        layout.setSpacing(self._spec.spacing)

        signals = {
            Command.PROJECT_NEW: self.newProjectRequested,
            Command.PROJECT_OPEN: self.openProjectRequested,
            Command.PROJECT_SAVE: self.saveProjectRequested,
            Command.IMPORT_SPECTRUM: self.importRequested,
            Command.ADD_REFERENCE: self.addReferenceRequested,
            Command.BAND_SEARCH: self.detectBandsRequested,
            Command.IDENTIFY: self.matchRequested,
            Command.SEARCH_SETTINGS: self.matchSettingsRequested,
            Command.NEXT_COMPONENT: self.residualSearchRequested,
            Command.EXPORT_FIGURE: self.exportRequested,
            Command.RESET_PROCESSING: self.resetProcessingRequested,
            Command.FIT_PLOT: self.fitPlotRequested,
            Command.MANAGE_DATABASES: self.databaseRequested,
            Command.MANAGE_PLUGINS: self.pluginsRequested,
            Command.PLOT_SETTINGS: self.plotSettingsRequested,
            Command.SPECTRAL_SETTINGS: self.spectralSettingsRequested,
        }
        self._invoke = None
        self._signals = signals
        self._command_buttons = {}
        for spec in self.presentation.buttons:
            button = self._button(spec, signals[spec.command])
            self._command_buttons[spec.command] = button
            self._button_widgets[spec.id] = button
            setattr(self, f"{spec.id}_button", button)
        for spec in self.presentation.buttons:
            if spec.initially_hidden:
                self._button_widgets[spec.id].hide()

        self._groups = []
        for index, group in enumerate(self.presentation.groups):
            if index == self._spec.stretch_before_group:
                layout.addStretch(1)
            self._groups.append(self._group(layout, [self._button_widgets[item.id] for item in group]))

        self.more_button = self._button(self._spec.more_button)
        self.more_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.more_button.setMenu(QMenu(self.more_button))
        self._overflow_actions: dict[QToolButton, QAction] = {}
        for key in self._spec.overflow_order:
            if key in self._button_widgets:
                self._add_overflow_action(self._button_widgets[key])
        self.more_button.menu().aboutToShow.connect(self._sync_overflow_actions)
        layout.addWidget(self.more_button)
        if self._spec.more_button.initially_hidden:
            self.more_button.hide()
        self._responsive_buttons = [self._button_widgets[spec.id] for spec in self.presentation.buttons if not spec.initially_hidden]
        self._icon_only_buttons = {self._button_widgets[spec.id] for spec in self.presentation.buttons if spec.icon_only}
        self._mode_buttons = {spec.mode: self._button_widgets[spec.id] for spec in self.presentation.buttons if spec.mode is not None}
        self._compact = [self._button_widgets[key] for key in self._spec.compact]
        self._fallback = [self._button_widgets[key] for key in self._spec.fallback if key in self._button_widgets]
        self._secondary = [self._button_widgets[key] for key in self._spec.secondary]
        self._plugin_tool_button: QToolButton | None = None
        self._plugin_overflow_menu: QMenu | None = None
        self._plugin_tool_items = ()
        self._apply_style()
        watch(self, "width", lambda bar: QTimer.singleShot(0, bar, bar._adapt_width), initial=False)

    def set_plugin_toolbar_actions(self, actions, invoke) -> None:
        items = tuple(actions)
        if self._plugin_tool_items == items:
            return
        self._plugin_tool_items = items
        if self._plugin_tool_button is None and items:
            button = self._button(ToolbarButtonSpec(
                "plugin_tools", None, "plugins", "Plugin tools", "Run an approved plugin tool",
                "pluginToolsToolbarButton", "Plugin tools",
            ))
            button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
            button.setMenu(QMenu(button))
            group = next(group for group, keys in zip(self._groups, self._spec.groups, strict=True) if "match" in keys)
            group.layout().addWidget(button)
            self._plugin_tool_button = button
            self._plugin_overflow_menu = caption(self.more_button.menu().addMenu("Plugin tools"), "Plugin tools", "setTitle")
            self._apply_style()
        button = self._plugin_tool_button
        if button is None or self._plugin_overflow_menu is None:
            return
        for menu in (button.menu(), self._plugin_overflow_menu):
            menu.clear()
            for id, label in items:
                action = menu.addAction(label.replace("&", "&&"))
                action.setData(id)
                action.triggered.connect(lambda _checked=False, tool_id=id: invoke(tool_id))
        self._adapt_width()

    def attach_layout_controls(self, edit_button: QToolButton, help_button: QToolButton) -> None:
        """Attach the exact XRD layout pin and help controls to the final group."""
        self.layout_button = edit_button
        self.help_button = help_button
        row = self._groups[self._spec.attachment_group].layout()
        for spec, button in zip(self._spec.attached_buttons, (edit_button, help_button), strict=True):
            if spec.rename_on_attach or button.text() == spec.label:
                caption(button, spec.label_key)
            button.setProperty("toolbarIcon", spec.icon)
            button.setIconSize(QSize(self._spec.icon_size, self._spec.icon_size))
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            button.setFixedHeight(self._spec.button_height)
            button.setAutoRaise(True)
            row.addWidget(button)
            self._buttons.append(button)
            self._responsive_buttons.append(button)
            if spec.id in self._spec.fallback:
                self._fallback.append(button)
            self._command_buttons[spec.command] = button
            self._add_overflow_action(button)
        self._apply_style()
        self._adapt_width()

    def bind_commands(self, invoke) -> None:
        self._invoke = invoke
        for command, signal in self._signals.items():
            signal.connect(self.presentation.callback("toolbar", command))
        for spec in self._spec.attached_buttons:
            self._command_buttons[spec.command].toggled.connect(
                lambda checked, key=spec.command: invoke("toolbar", key, checked)
            )

    def command_enabled(self, command: Command) -> bool:
        button = self._command_buttons.get(command)
        return button is None or button.isEnabled()

    def _trigger_overflow(self, button: QToolButton) -> None:
        if not button.isEnabled():
            return
        if self._invoke is None:
            button.click()  # Standalone toolbar, no desktop session.
            return
        command = next(k for k, b in self._command_buttons.items() if b is button)
        value = not button.isChecked() if command in (Command.EDIT_LAYOUT, Command.CONTEXT_HELP) else None
        self._invoke("toolbar", command, value)
        self._sync_overflow_actions()

    def _add_overflow_action(self, button: QToolButton) -> None:
        action = self.more_button.menu().addAction(button.text())
        action.triggered.connect(lambda _checked=False, source=button: self._trigger_overflow(source))
        self._overflow_actions[button] = action

    def _button(self, spec: ToolbarButtonSpec, signal=None) -> QToolButton:
        button = QToolButton(self)
        button.setObjectName(spec.object_name)
        caption(button, spec.label_key)
        caption(button, spec.accessible_name, "setAccessibleName")
        caption(button, spec.tooltip, "setToolTip")
        button.setProperty("toolbarIcon", spec.icon)
        button.setIconSize(QSize(self._spec.icon_size, self._spec.icon_size))
        button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonIconOnly if spec.icon_only else Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        button.setAutoRaise(True)
        button.setFixedHeight(self._spec.button_height)
        button.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        if spec.checkable:
            button.setCheckable(True)
        if spec.mode is not None:
            button.setProperty("searchMode", spec.mode)
        if signal is not None:
            button.clicked.connect(signal)
        self._buttons.append(button)
        return button

    def _group(self, layout: QHBoxLayout, buttons: list[QToolButton]) -> QFrame:
        group = QFrame(self)
        group.setObjectName("toolbarGroup")
        row = QHBoxLayout(group)
        row.setContentsMargins(*self._spec.group_margins)
        row.setSpacing(self._spec.group_spacing)
        for button in buttons:
            row.addWidget(button)
        layout.addWidget(group)
        return group

    def _required_width(self) -> int:
        groups = [group for group in self._groups if not group.isHidden()]
        width = sum(group.layout().sizeHint().width() for group in groups)
        if not self.more_button.isHidden():
            width += self.more_button.sizeHint().width()
        return width + self._spec.margins[0] + self._spec.margins[2] + self._spec.spacing * len(groups)

    def minimumSizeHint(self) -> QSize:
        return QSize(0, self._spec.height)

    def _refresh_groups(self) -> None:
        for group in self._groups:
            row = group.layout()
            group.setVisible(any(not row.itemAt(index).widget().isHidden() for index in range(row.count())))
            row.invalidate()

    def _adapt_width(self) -> None:
        if not hasattr(self, "_secondary"):
            return
        for button in self._responsive_buttons:
            button.setToolButtonStyle(
                Qt.ToolButtonStyle.ToolButtonIconOnly if button in self._icon_only_buttons
                else Qt.ToolButtonStyle.ToolButtonTextBesideIcon
            )
            button.show()
        plugin_button = self._plugin_tool_button
        if plugin_button is not None:
            plugin_button.setVisible(bool(self._plugin_tool_items))
        self.more_button.hide()
        self._refresh_groups()
        if self._required_width() > self.width():
            for button in self._compact:
                button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
            for group in self._groups:
                group.layout().invalidate()
        if self._required_width() > self.width():
            for button in self._secondary:
                button.hide()
            if plugin_button is not None:
                plugin_button.hide()
            self.more_button.show()
            self._refresh_groups()
            for key in self._spec.overflow_icon_only:
                self._button_widgets[key].setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
            for button in self._fallback:
                if self._required_width() <= self.width():
                    break
                button.hide()
                self._refresh_groups()
        self._sync_overflow_actions()
        self.layout().invalidate()
        self.layout().activate()

    def _sync_overflow_actions(self) -> None:
        for button, action in self._overflow_actions.items():
            action.setText(button.text())
            action.setIcon(button.icon())
            action.setEnabled(button.isEnabled())
            action.setVisible(button.isHidden())
            action.setToolTip(button.toolTip())
            action.setCheckable(button.isCheckable())
            action.setChecked(button.isChecked())
        if self._plugin_overflow_menu is not None and self._plugin_tool_button is not None:
            self._plugin_overflow_menu.menuAction().setVisible(
                bool(self._plugin_tool_items) and self._plugin_tool_button.isHidden(),
            )

    def set_search_mode(self, mode: str) -> None:
        if mode not in self._spec.search_modes:
            raise ValueError(f"Unknown search mode: {mode}")
        for key in self._spec.search_modes:
            if key in self._mode_buttons:
                self._mode_buttons[key].setChecked(mode == key)
        self._sync_overflow_actions()

    def _apply_style(self, dark: bool | None = None) -> None:
        if self._applying_style:
            return
        self._applying_style = True
        if dark is not None:
            self._theme_override = bool(dark)
        elif self._theme_override is not None:
            dark = self._theme_override
        colors = theme_colors(dark) if dark is not None else theme_colors(widget=self)
        try:
            self.setStyleSheet(
                f"QWidget#finderTopToolBar {{ background: {colors['bg']}; border: 1px solid {IR_RAMAN_BRAND_CRIMSON}; border-radius: 10px; }}"
                f"QFrame#toolbarGroup {{ background: {colors['panel']}; border: 1px solid {IR_RAMAN_BRAND_CRIMSON}; border-radius: 8px; }}"
                f"QWidget#finderTopToolBar QToolButton {{ background: {colors['button']}; color: {colors['text']}; border: 1px solid {colors['button_border']}; border-radius: 6px; padding: 4px 9px; font-weight: 500; }}"
                f"QWidget#finderTopToolBar QToolButton:hover:enabled {{ background: {colors['button_hover']}; border-color: {BRAND_ACCENT_BORDER}; }}"
                f"QWidget#finderTopToolBar QToolButton:pressed {{ background: {colors['button_pressed']}; border-color: {BRAND_ACCENT_BORDER}; }}"
                f"QWidget#finderTopToolBar QToolButton:focus {{ border-color: {BRAND_ACCENT_BORDER}; }}"
                "QWidget#finderTopToolBar QToolButton#command_match { border-top-right-radius: 0; border-bottom-right-radius: 0; }"
                "QWidget#finderTopToolBar QToolButton#command_match_settings {"
                " border-top-left-radius: 0; border-bottom-left-radius: 0; margin-left: -2px; padding-left: 5px; padding-right: 5px; }"
                f"QWidget#finderTopToolBar QToolButton[searchMode=\"auto\"]:checked {{ background: {BRAND_ACCENT}; color: #ffffff; border-color: {BRAND_ACCENT_BORDER}; }}"
                f"QWidget#finderTopToolBar QToolButton[searchMode=\"auto\"]:checked:hover:enabled {{ background: {colored_hover_background(BRAND_ACCENT)}; color: #ffffff; border-color: {BRAND_ACCENT_BORDER}; }}"
                f"QWidget#finderTopToolBar QToolButton[searchMode=\"bands\"]:checked {{ background: {BRAND_BANDS}; color: #ffffff; border-color: {BRAND_ACCENT_BORDER}; }}"
                f"QWidget#finderTopToolBar QToolButton[searchMode=\"bands\"]:checked:hover:enabled {{ background: {colored_hover_background(BRAND_BANDS)}; color: #ffffff; border-color: {BRAND_ACCENT_BORDER}; }}"
                f"QWidget#finderTopToolBar QToolButton#editLayoutButton:checked {{ background: {BRAND_BANDS}; color: #ffffff; border-color: {BRAND_ACCENT_BORDER}; }}"
                f"QWidget#finderTopToolBar QToolButton#editLayoutButton:checked:hover:enabled {{ background: {colored_hover_background(BRAND_BANDS)}; }}"
                "QWidget#finderTopToolBar QToolButton#contextHelpButton:checked { background: #8f2f66; color: #ffffff; border-color: #d060a0; }"
                f"QWidget#finderTopToolBar QToolButton#contextHelpButton:checked:hover:enabled {{ background: {colored_hover_background('#8f2f66')}; }}"
                f"QWidget#finderTopToolBar QToolButton:disabled {{ background: transparent; color: {colors['muted']}; border-color: transparent; }}"
                "QWidget#finderTopToolBar QToolButton::menu-indicator { image: none; width: 0px; }"
            )
            self.more_button.menu().setStyleSheet(
                f"QMenu {{ background: {colors['panel']}; color: {colors['text']}; border: 1px solid {colors['border']}; padding: 5px; }}"
                f"QMenu::item {{ color: {colors['text']}; padding: 7px 22px 7px 30px; border-radius: 4px; }}"
                f"QMenu::item:selected {{ background: {colors['hover']}; }}"
                f"QMenu::item:disabled {{ color: {colors['muted']}; }}"
            )
            if self._plugin_tool_button is not None:
                self._plugin_tool_button.menu().setStyleSheet(self.more_button.menu().styleSheet())
            for button in self._buttons:
                button.setIcon(toolbar_icon(str(button.property("toolbarIcon")), colors["text"], colors["muted"]))
        finally:
            self._applying_style = False

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._adapt_width()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.PaletteChange, QEvent.Type.ApplicationPaletteChange):
            self._apply_style(self._theme_override)
            self._adapt_width()
