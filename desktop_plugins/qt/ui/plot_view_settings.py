from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Signal, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPushButton, QScrollArea, QSizePolicy, QSpinBox, QTabWidget, QToolButton, QVBoxLayout, QWidget,
)

from vibrational_finder.interface_model.plot_appearance import FACTORY_PLOT_APPEARANCE, appearance_form_values
from vibrational_finder.plot_appearance_preferences import default_plot_appearance, save_plot_defaults
from vibrational_finder.ui import language as i18n


class NoWheelSpinBox(QSpinBox):
    def wheelEvent(self, event) -> None:
        event.ignore()


class NoWheelDoubleSpinBox(QDoubleSpinBox):
    def wheelEvent(self, event) -> None:
        event.ignore()


class CollapsibleSection(QWidget):
    def __init__(self, title: str, content: QWidget, expanded: bool = True, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("viewSection")
        self.toggle = QToolButton()
        self.toggle.setObjectName("viewSectionHeader")
        i18n.caption(self.toggle, title)
        self.toggle.setCheckable(True)
        self.toggle.setChecked(expanded)
        self.toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.toggle.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        self.toggle.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.toggle.setMinimumHeight(30)
        self.toggle.clicked.connect(self._set_expanded)

        self.content = content
        self.content.setObjectName("viewSectionContent")
        self.content.setVisible(expanded)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.toggle)
        layout.addWidget(self.content)

    def _set_expanded(self, expanded: bool) -> None:
        self.toggle.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        self.content.setVisible(expanded)

class PlotViewSettingsWidget(QWidget):
    settingsChanged = Signal(object)

    def __init__(self, sections_by_tab, parent=None):
        super().__init__(parent)
        self.setObjectName("plotViewSettings")
        self.widgets = {}
        self._values = {}
        self._ratio_fields = []
        layout = QVBoxLayout(self)
        tabs = QTabWidget()
        tabs.setObjectName("plotViewTabs")
        layout.addWidget(tabs)
        for label, sections in sections_by_tab:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            content = QWidget()
            contents = QVBoxLayout(content)
            if label == "Profile":
                self._add_accepted_components(contents)
            for title, fields in sections:
                group = QWidget()
                form = QFormLayout(group)
                for field in fields:
                    self._add_field(form, field)
                contents.addWidget(CollapsibleSection(title, group, expanded=title in ("Axes", "Bottom", "Left", "Plot Area", "Layers")))
            contents.addStretch()
            scroll.setWidget(content)
            i18n.caption(tabs, label, "setTabText", tabs.addTab(scroll, label))
        buttons = QHBoxLayout()
        for label, callback in (
            ("Reset view", lambda: self.settingsChanged.emit({**FACTORY_PLOT_APPEARANCE, **default_plot_appearance()})),
            ("Save as default", self._save_default),
            ("Factory reset", lambda: self.settingsChanged.emit(dict(FACTORY_PLOT_APPEARANCE))),
        ):
            button = i18n.caption(QPushButton(), label)
            buttons.addWidget(button)
            button.clicked.connect(callback)
        buttons.addStretch()
        layout.addLayout(buttons)

    def _add_accepted_components(self, contents):
        from vibrational_finder.ui.accepted_components_workspace import AcceptedComponentsWorkspace

        self.active_profile_label = QLabel()
        self.active_profile_label.setObjectName("activeProfileLabel")
        self.active_profile_label.setWordWrap(True)
        contents.addWidget(self.active_profile_label)
        self.set_active_profile_label("")
        self.profile_candidates_workspace = AcceptedComponentsWorkspace()
        self.profile_candidates_workspace.setObjectName("profileAcceptedComponentsPanel")
        self.profile_candidates_workspace.title_label.hide()
        self.profile_candidates_workspace.setMinimumHeight(150)
        contents.addWidget(CollapsibleSection("Accepted results", self.profile_candidates_workspace))

    def set_active_profile_label(self, text, *, comparison=False):
        def refresh(label):
            if text:
                label.setText(i18n.tr("Active spectrum: {name}").format(name=text))
            else:
                label.setText(i18n.tr("Reference comparison" if comparison else "Active spectrum: none"))
        i18n.watch(self.active_profile_label, "profile", refresh)

    def _add_field(self, form, field):
        control = None
        if field.choices:
            widget = QComboBox()
            for value, label in field.choices:
                i18n.choice(widget, label, value)
            widget.currentIndexChanged.connect(lambda _: self._edit(field, widget.currentData()))
        elif isinstance(field.default, bool):
            widget = QCheckBox()
            widget.toggled.connect(lambda value: self._edit(field, value))
        elif field.bounds:
            integer = isinstance(field.default, int)
            widget = NoWheelSpinBox() if integer else NoWheelDoubleSpinBox()
            if not integer:
                widget.setDecimals(4 if field.key.endswith("_tick_spacing") else 2)
            minimum, maximum, step = field.bounds
            widget.setRange(minimum, maximum)
            widget.setSingleStep(step)
            widget.setKeyboardTracking(False)
            widget.valueChanged.connect(lambda value: self._edit(field, value))
            if field.key.endswith("_tick_spacing"):
                widget.setSpecialValueText(i18n.tr("Auto"))
        else:
            widget = QLineEdit()
            if not field.color:
                from .label_input import enable_indices
                enable_indices(widget)
            widget.editingFinished.connect(lambda: self._edit(field, widget.text()))
            if field.color:
                control = QWidget()
                row = QHBoxLayout(control)
                row.setContentsMargins(0, 0, 0, 0)
                row.addWidget(widget)
                choose = i18n.caption(QPushButton(), "Color")
                row.addWidget(choose)
                choose.clicked.connect(lambda: self._choose_color(field, widget))
        label = i18n.label(field.label)
        form.addRow(label, control or widget)
        self.widgets[field.key] = widget
        widget.setObjectName(field.key)
        if field.key in ("custom_aspect_width", "custom_aspect_height"):
            self._ratio_fields.extend((label, widget))

    def _choose_color(self, field, widget):
        color = QColorDialog.getColor(QColor(widget.text() or field.default or "#d81b60"), self)
        if color.isValid():
            self._edit(field, color.name())

    def _edit(self, field, value):
        try:
            value = field.parse(value)
        except (ValueError, TypeError):
            self.set_settings(self._values)
            QMessageBox.warning(self, i18n.tr("Plot settings"), i18n.tr("Invalid value for {field}.").format(
                field=i18n.tr(field.label)))
            return
        if value != self._values.get(field.key):
            self.settingsChanged.emit({field.key: value})

    def set_settings(self, settings):
        self._values = appearance_form_values(settings)
        for key, value in self._values.items():
            widget = self.widgets[key]
            with QSignalBlocker(widget):
                if isinstance(widget, QCheckBox):
                    widget.setChecked(value)
                elif isinstance(widget, QComboBox):
                    widget.setCurrentIndex(max(0, widget.findData(value)))
                elif isinstance(widget, QLineEdit):
                    widget.setText(value)
                else:
                    widget.setValue(value)
        for widget in self._ratio_fields:
            widget.setEnabled(self._values["aspect_mode"] == "Custom")

    def _save_default(self):
        try:
            save_plot_defaults(self._values)
        except OSError as exc:
            QMessageBox.warning(self, i18n.tr("Plot settings"), str(exc))
