from __future__ import annotations

from vibrational_finder.ui.wrapping_layout import WrappingLayout
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QLabel, QPushButton, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from vibrational_finder.ui.language import caption
from vibrational_finder.interface_model import STANDARD_INTERFACE
from vibrational_finder.interface_model.commands import Command
from vibrational_finder.ui.plot_view_settings import CollapsibleSection


class FinderActionBar(QWidget):
    processingSectionRequested = Signal(str)
    undoProcessingRequested = Signal()
    redoProcessingRequested = Signal()
    resetProcessingRequested = Signal()
    processingSectionCollapsed = Signal(str)

    def __init__(self, parent: QWidget | None = None, *, interface=STANDARD_INTERFACE) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self.processing_scroll = QScrollArea()
        self.processing_scroll.setObjectName("processingScroll")
        viewport = self.processing_scroll.viewport()
        viewport.setObjectName("processingViewport")
        viewport.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.processing_scroll.setWidgetResizable(True)
        self.processing_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        body = QWidget()
        body.setObjectName("processingBody")
        body.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)
        self.processing_availability_label = QLabel()
        self.processing_availability_label.setObjectName("processingAvailabilityLabel")
        self.processing_availability_label.setWordWrap(True)
        history_row = WrappingLayout()
        history_bindings = {
            Command.UNDO_PROCESSING: ("undo_processing_button", "undoProcessingButton", self.undoProcessingRequested),
            Command.REDO_PROCESSING: ("redo_processing_button", "redoProcessingButton", self.redoProcessingRequested),
            Command.RESET_PROCESSING: ("reset_processing_button", "resetProcessingButton", self.resetProcessingRequested),
        }
        short = {Command.UNDO_PROCESSING: "Undo", Command.REDO_PROCESSING: "Redo",
                 Command.RESET_PROCESSING: "Reset"}
        for spec in interface.processing_history_buttons:
            attribute, object_name, signal = history_bindings[spec.command]
            button = caption(QPushButton(), short[spec.command])
            caption(button, spec.label_key, "setToolTip")
            button.setObjectName(object_name)
            button.clicked.connect(signal)
            setattr(self, attribute, button)
            history_row.addWidget(button)
        layout.addWidget(self.processing_availability_label)
        layout.addLayout(history_row)
        self._plugin_tools = QWidget()
        self._plugin_tools.setObjectName("pluginToolsProcessing")
        QVBoxLayout(self._plugin_tools).setContentsMargins(0, 0, 0, 0)
        self._plugin_tools.hide()
        self._plugin_tool_items = ()
        layout.addWidget(self._plugin_tools)
        self._plugin_editor_host = QWidget()
        QVBoxLayout(self._plugin_editor_host).setContentsMargins(0, 0, 0, 0)
        self._plugin_editor_host.hide()
        layout.addWidget(self._plugin_editor_host)
        self._preprocessing_sections: dict[str, CollapsibleSection] = {}
        self._preprocessing_hosts: dict[str, QWidget] = {}
        self._preprocessing_placeholders: dict[str, QLabel] = {}
        self._section_editors: dict[str, QWidget] = {}
        self.section_specs = {p.key: p for p in interface.processing_sections}
        for spec in interface.processing_sections:
            key = spec.key
            host = QWidget()
            host_layout = QVBoxLayout(host)
            host_layout.setContentsMargins(8, 8, 8, 8)
            placeholder = caption(QLabel(), spec.hint)
            placeholder.setObjectName("processingPlaceholder")
            placeholder.setWordWrap(True)
            host_layout.addWidget(placeholder)
            section = CollapsibleSection(spec.title, host, expanded=spec.initially_expanded)
            caption(section.toggle, spec.title_key)
            # Long translated headers should not force scrolling for the whole form.
            section.toggle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            caption(section.toggle, spec.title_key, "setToolTip")
            section.toggle.clicked.connect(lambda checked, item_key=key: self._section_toggled(item_key, checked))
            self._preprocessing_sections[key] = section
            self._preprocessing_hosts[key] = host
            self._preprocessing_placeholders[key] = placeholder
            layout.addWidget(section)
        layout.addStretch(1)
        self.processing_scroll.setWidget(body)
        root.addWidget(self.processing_scroll)
        self.set_processing_available(False, interface.processing_unavailable_hint)
        self.set_history_available(False, False)

    def preprocessing_section_keys(self) -> tuple[str, ...]:
        return tuple(self._preprocessing_sections)

    def set_plugin_panel_actions(self, actions, invoke) -> None:
        items = tuple(actions)
        if self._plugin_tool_items == items:
            return
        self._plugin_tool_items = items
        layout = self._plugin_tools.layout()
        while layout.count():
            widget = layout.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        self._plugin_tools.setVisible(bool(items))
        if not items:
            return
        heading = caption(QLabel(), "Plugin tools")
        heading.setProperty("uiRole", "sectionTitle")
        layout.addWidget(heading)
        for id, label in items:
            button = QPushButton(label.replace("&", "&&"))
            button.setToolTip(label)
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            button.setProperty("pluginToolId", id)
            button.clicked.connect(lambda _checked=False, tool_id=id: invoke(tool_id))
            layout.addWidget(button)

    def reveal_processing_section(self, key: str) -> None:
        section = self._preprocessing_sections[key]
        section.toggle.setChecked(True)
        section._set_expanded(True)
        self.processing_scroll.ensureWidgetVisible(section)

    def set_plugin_editor(self, editor: QWidget | None) -> None:
        layout = self._plugin_editor_host.layout()
        while layout.count():
            widget = layout.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        self._plugin_editor_host.setVisible(editor is not None)
        if editor is not None:
            layout.addWidget(editor)
            self.processing_scroll.ensureWidgetVisible(self._plugin_editor_host)

    def section_editor(self, key: str) -> QWidget | None:
        return self._section_editors.get(key)

    def set_section_editor(self, key: str, editor: QWidget) -> None:
        self.clear_section_editor(key)
        self._preprocessing_placeholders[key].hide()
        editor.setParent(self._preprocessing_hosts[key])
        self._preprocessing_hosts[key].layout().addWidget(editor)
        self._section_editors[key] = editor
        editor.show()

    def clear_section_editor(self, key: str, *, collapse: bool = False) -> None:
        editor = self._section_editors.pop(key, None)
        if editor is not None:
            self._preprocessing_hosts[key].layout().removeWidget(editor)
            editor.setParent(None)
            editor.deleteLater()
        self._preprocessing_placeholders[key].show()
        if collapse:
            section = self._preprocessing_sections[key]
            section.toggle.setChecked(False)
            section._set_expanded(False)

    def set_processing_available(self, available: bool, reason: str = "") -> None:
        caption(self.processing_availability_label, "" if available else reason)
        self.processing_availability_label.setVisible(not available and bool(reason))
        for section in self._preprocessing_sections.values():
            section.toggle.setEnabled(available)

    def set_history_available(self, can_undo: bool, can_reset: bool, can_redo: bool = False) -> None:
        self.redo_processing_button.setEnabled(can_redo)
        self.undo_processing_button.setEnabled(can_undo)
        self.reset_processing_button.setEnabled(can_reset)

    def _section_toggled(self, key: str, checked: bool) -> None:
        if not checked:
            self.processingSectionCollapsed.emit(key)
            return
        self.processingSectionRequested.emit(key)
