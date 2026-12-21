from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QToolButton, QVBoxLayout, QWidget

from vibrational_finder.ui.language import caption
from vibrational_finder.interface_model import STANDARD_INTERFACE
from vibrational_finder.interface_model.commands import Command


class ProjectControlsWidget(QWidget):
    """Compact project-tree controls matching the XRD Finder sidebar."""

    addSeriesRequested = Signal()
    moveRequested = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("projectControls")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 10, 8, 4)
        layout.setSpacing(6)

        series_button = STANDARD_INTERFACE.project_add_series
        self.add_series_button = caption(QPushButton(), series_button.label_key)
        self.add_series_button.setObjectName("seriesAddButton")
        self.add_series_button.setAccessibleName(series_button.accessible_name)
        self.add_series_button.setMinimumHeight(26)
        caption(self.add_series_button, series_button.tooltip, "setToolTip")
        self.add_series_button.clicked.connect(self.addSeriesRequested)
        layout.addWidget(self.add_series_button)

        order_row = QHBoxLayout()
        order_row.setContentsMargins(0, 0, 0, 0)
        order_row.setSpacing(4)
        order_row.addWidget(caption(QLabel(), STANDARD_INTERFACE.project_order_label))
        order_bindings = {
            Command.MOVE_UP: ("move_up_button", "moveUpButton", -1),
            Command.MOVE_DOWN: ("move_down_button", "moveDownButton", 1),
        }
        for spec in STANDARD_INTERFACE.project_order_buttons:
            attribute, object_name, direction = order_bindings[spec.command]
            button = QToolButton()
            button.setObjectName(object_name)
            caption(button, spec.label_key)
            caption(button, spec.tooltip, "setToolTip")
            button.clicked.connect(lambda _checked=False, delta=direction: self.moveRequested.emit(delta))
            setattr(self, attribute, button)
            order_row.addWidget(button)
        order_row.addStretch(1)
        layout.addLayout(order_row)
