from __future__ import annotations

from PySide6.QtCore import Signal, Qt
from PySide6.QtWidgets import QBoxLayout, QComboBox, QHBoxLayout, QLabel, QLayout, QSizePolicy, QSlider, QToolButton, QWidget

from vibrational_finder.ui.language import caption, choice, tr, watch
from vibrational_finder.core.models import SignalKind
from vibrational_finder.interface_model.commands import Command
from vibrational_finder.interface_model.plot_controls import PLOT_CONTROLS
from vibrational_finder.ui.wrapping_layout import WrappingLayout


class SpectrumDisplayButton(QToolButton):
    """Two spectrum display modes with the combo-like API used by project files."""

    _MODES = tuple(key for key, _label in PLOT_CONTROLS.display_modes)

    def __init__(self) -> None:
        super().__init__()
        self.setCheckable(True)
        self.setProperty("plotToggle", True)
        self._sync_text(False)
        self.toggled.connect(self._sync_text)

    def _sync_text(self, checked: bool) -> None:
        caption(self, PLOT_CONTROLS.display_modes[int(checked)][1])

    def currentText(self) -> str:
        return self._MODES[int(self.isChecked())]

    def setCurrentText(self, mode: str) -> None:
        if mode in self._MODES:
            self.setChecked(bool(self._MODES.index(mode)))
            self._sync_text(self.isChecked())

    def findText(self, mode: str) -> int:
        try:
            return self._MODES.index(mode)
        except ValueError:
            return -1

    def currentIndex(self) -> int:
        return int(self.isChecked())

    def setCurrentIndex(self, index: int) -> None:
        if index in (0, 1):
            self.setChecked(bool(index))
            self._sync_text(self.isChecked())


class FinderPlotControlBar(QWidget):
    spectrumDisplayModeChanged = Signal(str)
    plotAspectModeChanged = Signal(str)
    spectrumOffsetPercentChanged = Signal(int)
    normalizeSpectraChanged = Signal(bool)
    axisCalibrationChanged = Signal(bool)
    allObservedBlackChanged = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("finderPlotControlBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._bar_layout = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self._bar_layout.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self._bar_layout.setContentsMargins(6, 3, 6, 3)
        self._bar_layout.setSpacing(4)
        self._controls = QWidget()
        self._flow_layout = WrappingLayout(self._controls)

        self.spectrum_display_mode = SpectrumDisplayButton()
        caption(self.spectrum_display_mode, PLOT_CONTROLS.display_tooltip, "setToolTip")
        self.spectrum_display_mode.toggled.connect(
            lambda checked: self.spectrumDisplayModeChanged.emit(PLOT_CONTROLS.display_modes[int(checked)][0])
        )
        self.plot_aspect_mode = QComboBox()
        for mode in PLOT_CONTROLS.aspect_modes:
            choice(self.plot_aspect_mode, mode, mode)
        caption(self.plot_aspect_mode, PLOT_CONTROLS.aspect_tooltip, "setToolTip")
        self.plot_aspect_mode.currentIndexChanged.connect(
            lambda _: self.plotAspectModeChanged.emit(self.plot_aspect_mode.currentData())
        )
        toggle_bindings = {
            Command.NORMALIZE_DISPLAY: ("normalize_checkbox", self.normalizeSpectraChanged),
            Command.CALIBRATE_AXIS: ("axis_calibration_checkbox", self.axisCalibrationChanged),
            Command.ALL_OBSERVED_BLACK: ("all_observed_black_button", self.allObservedBlackChanged),
        }
        toggle_widgets = {}
        for spec in PLOT_CONTROLS.toggles:
            button = caption(self._toggle_button(spec.label), spec.label_key)
            caption(button, spec.tooltip, "setToolTip")
            attribute, signal = toggle_bindings[spec.command]
            if spec.command == Command.CALIBRATE_AXIS:
                button.clicked.connect(lambda _checked: self.axisCalibrationChanged.emit(True))
            else:
                button.toggled.connect(signal)
            setattr(self, attribute, button)
            toggle_widgets[spec.id] = button
        offset = PLOT_CONTROLS.offset
        self.offset_slider = QSlider(Qt.Orientation.Horizontal)
        self.offset_slider.setRange(offset.minimum, offset.maximum)
        self.offset_slider.setValue(offset.default)
        self.offset_slider.setMinimumWidth(100)
        self.offset_value = QLabel(f"{offset.default}%")
        self.offset_slider.valueChanged.connect(lambda value: self.offset_value.setText(f"{value}%"))
        self.offset_slider.valueChanged.connect(self.spectrumOffsetPercentChanged)

        controls = {
            "display": self.spectrum_display_mode,
            "aspect": self.plot_aspect_mode,
            "offset_label": caption(QLabel(), offset.label_key),
            "offset": self.offset_slider,
            "offset_value": self.offset_value,
            **toggle_widgets,
        }
        for group_ids in PLOT_CONTROLS.groups:
            group = QWidget()
            row = QHBoxLayout(group)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(6)
            for control_id in group_ids:
                row.addWidget(controls[control_id])
            self._flow_layout.addWidget(group)
        self._bar_layout.addWidget(self._controls, 1)

        self.cursor_position_status_label = QLabel()
        self.cursor_position_status_label.setObjectName("cursorReadout")
        self.cursor_position_status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._bar_layout.addWidget(self.cursor_position_status_label, 0, Qt.AlignmentFlag.AlignRight)
        self.set_cursor_readout()
        for button in (self.spectrum_display_mode, *toggle_widgets.values()):
            button.toggled.connect(lambda _checked: self._update_control_layout())
        self._update_control_layout()

    @staticmethod
    def _toggle_button(text: str) -> QToolButton:
        button = QToolButton()
        button.setText(text)
        button.setCheckable(True)
        button.setProperty("plotToggle", True)
        return button

    def set_cursor_readout(
        self,
        *,
        position: float | None = None,
        intensity: float | None = None,
        kind: SignalKind = SignalKind.UNKNOWN,
        x_unit: str = "",
        delta: str = "",
    ) -> None:
        label = "Raman shift" if kind == SignalKind.RAMAN else "Wavenumber" if kind == SignalKind.FTIR else "Position"
        if x_unit == "nm":
            label = "Scattered wavelength" if kind == SignalKind.RAMAN else "Wavelength"
        unit = x_unit or "cm-1"
        if position is None or intensity is None:
            text = "x: -    I: -"
            suffix = ": -    I: -"
        else:
            text = f"x: {position:.3f}    I: {intensity:.4g}"
            suffix = f": {position:.3f} {unit}    I: {intensity:.4g}"
        if delta:
            text += "   " + delta
            suffix += "   " + delta
        self.cursor_position_status_label.setText(text)
        watch(self.cursor_position_status_label, "cursor", lambda widget: widget.setToolTip(tr(label) + suffix))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_control_layout()

    def _update_control_layout(self) -> None:
        available = max(1, self.width() - 12)
        cursor_width = self.cursor_position_status_label.sizeHint().width()
        horizontal = self._flow_layout.sizeHint().width() + cursor_width + 4 <= available
        self._bar_layout.setDirection(QBoxLayout.Direction.LeftToRight if horizontal else QBoxLayout.Direction.TopToBottom)
        controls_width = available - cursor_width - 4 if horizontal else available
        height = self._flow_layout.heightForWidth(max(1, controls_width))
        self._controls.setFixedHeight(height)
        cursor_height = self.cursor_position_status_label.sizeHint().height()
        total = (max(height, cursor_height) if horizontal else height + cursor_height + 4) + 6
        self.setFixedHeight(total)
        self.updateGeometry()
