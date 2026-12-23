from __future__ import annotations

import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFormLayout, QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from vibrational_finder.interface_model.bands import (
    BAND_CARD_FIELDS, BAND_PROFILE_COLOR, band_card_values, band_profile_ranges,
)
from vibrational_finder.plugin_api.plot_bands import BandCardView
from vibrational_finder.ui import language as i18n


class BandInformationCard(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("bandInformationCard")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setMinimumWidth(260)
        self.setMaximumWidth(360)
        self.model: BandCardView | None = None
        title = i18n.label("Band information")
        self.close_button = QPushButton("×")
        self.close_button.setAccessibleName(i18n.tr("Close"))
        self.close_button.setFixedWidth(28)
        self.close_button.clicked.connect(self.hide)
        header = QHBoxLayout()
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.close_button)

        self.local_plot = pg.PlotWidget()
        self.local_plot.setObjectName("bandLocalProfile")
        self.local_plot.setMaximumHeight(120)
        self.local_plot.setMouseEnabled(x=False, y=False)
        self.local_plot.setMenuEnabled(False)
        self.local_plot.hideAxis("left")
        self.local_plot.hideAxis("bottom")
        self.local_plot.hideButtons()
        self.profile_curve = self.local_plot.plot(pen=pg.mkPen(BAND_PROFILE_COLOR, width=1.5))

        self.values = {}
        form = QFormLayout()
        for key, label in BAND_CARD_FIELDS:
            value = QLabel("—")
            value.setTextFormat(Qt.TextFormat.PlainText)
            value.setWordWrap(True)
            self.values[key] = value
            form.addRow(i18n.label(label), value)
        layout = QVBoxLayout(self)
        layout.addLayout(header)
        layout.addWidget(self.local_plot)
        layout.addLayout(form)
        self.hide()

    def set_view(self, model: BandCardView | None) -> None:
        previous = self.model.profile if self.model else None
        self.model = model
        if model is None:
            self.hide()
        else:
            for key, text in band_card_values(model).items():
                self.values[key].setText(text)
        profile = model.profile if model else None
        if profile == previous:
            return
        if profile is None:
            self.profile_curve.setData([], [], symbol=None)
        else:
            self.profile_curve.setData(profile.x, profile.y, symbol="o" if len(profile.x) == 1 else None,
                                       symbolSize=5, symbolBrush=BAND_PROFILE_COLOR, symbolPen=None)
            x_range, y_range = band_profile_ranges(profile)
            self.local_plot.setRange(xRange=x_range, yRange=y_range, padding=0)

    def show_anchored(self) -> None:
        if self.model is None:
            return
        parent = self.parentWidget()
        if parent is not None:
            self.adjustSize()
            self.move(max(8, parent.width() - self.width() - 18), 52)
        self.show()
        self.raise_()
