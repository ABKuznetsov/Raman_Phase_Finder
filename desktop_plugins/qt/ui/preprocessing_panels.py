from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from vibrational_finder.ui import language as i18n
from vibrational_finder.plugin_api.background import MethodRef, normalize_parameters
from vibrational_finder.ui.numerical_method_fields import (
    NumericalMethodFields, refresh_method_choices, select_method_choice,
)

if TYPE_CHECKING:
    from vibrational_finder.plugin_host.background_releases import BackgroundMethodSpec


BACKGROUND_METHOD_LABELS = {
    "auto": "arPLS (auto)",
    "arpls": "arPLS",
    "asls": "AsLS",
    "snip": "SNIP",
    "rolling_ball": "rolling ball",
}


def background_method_label(method: str, degree: int | None = None) -> str:
    if method == "polynomial":
        return f"polynomial {degree}" if degree is not None else "polynomial"
    return BACKGROUND_METHOD_LABELS.get(method, method)


def preprocessing_panel_style(dark: bool = False) -> str:
    if dark:
        panel = "#202124"
        text = "#f1f3f4"
        input_bg = "#2b2f34"
        button_bg = "#33383e"
        border = "#4a5057"
        hover = "#4aa3df"
        slider = "#4a5057"
        tick = "#8c96a3"
    else:
        panel = "#ffffff"
        text = "#111827"
        input_bg = "#f8fafc"
        button_bg = "#e5e7eb"
        border = "#cbd5e1"
        hover = "#2563eb"
        slider = "#d1d5db"
        tick = "#6b7280"
    return (
        f"QWidget#preprocessingPanel {{ background-color: {panel}; border: 1px solid {border}; border-radius: 6px; }}"
        f"QLabel {{ color: {text}; }}"
        f"QComboBox, QDoubleSpinBox {{ background: {input_bg}; color: {text}; border: 1px solid {border}; padding: 3px; }}"
        f"QPushButton {{ background: {button_bg}; color: {text}; border: 1px solid {border}; border-radius: 4px; padding: 5px 12px; }}"
        f"QPushButton:hover {{ border-color: {hover}; }}"
        f"QSlider::groove:horizontal {{ height: 5px; background: {slider}; border-radius: 2px; }}"
        f"QSlider::handle:horizontal {{ width: 15px; margin: -5px 0; border-radius: 7px; background: {hover}; }}"
        f"QSlider::tick:horizontal {{ background: {tick}; width: 1px; }}"
    )


class _OddWindowMixin:
    def _odd(self, value: int) -> int:
        value = max(3, int(value))
        return value if value % 2 else value + 1


class _SliderRow(QWidget):
    released = Signal()

    def __init__(self, minimum: int, maximum: int, value: int, suffix: str = "", parent=None) -> None:
        super().__init__(parent)
        self._suffix = suffix
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(minimum, maximum)
        self.slider.setValue(value)
        self.slider.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.slider.setTickInterval(max(1, (maximum - minimum) // 8))
        self.value_label = QLabel()
        self.value_label.setMinimumWidth(58)
        self.value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.slider.valueChanged.connect(self._update_label)
        self.slider.sliderReleased.connect(self.released)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(self.slider, 1)
        layout.addWidget(self.value_label)
        self._update_label(value)

    def value(self) -> int:
        return int(self.slider.value())

    def set_value(self, value: int) -> None:
        self.slider.setValue(int(value))
        self._update_label(int(value))

    def setEnabled(self, enabled: bool) -> None:  # noqa: N802
        super().setEnabled(enabled)
        self.slider.setEnabled(enabled)
        self.value_label.setEnabled(enabled)

    def _update_label(self, value: int) -> None:
        self.value_label.setText(f"{int(value)}{self._suffix}")


class _PanelButtonsMixin:
    previewRequested: Signal
    applyRequested: Signal
    cancelRequested: Signal

    def _button_row(self) -> QHBoxLayout:
        auto_button = i18n.caption(QPushButton(), "Auto")
        cancel_button = i18n.caption(QPushButton(), "Cancel")
        ok_button = QPushButton("OK")
        self._ok_button = ok_button
        auto_button.clicked.connect(self.apply_auto)
        cancel_button.clicked.connect(self.cancelRequested)
        ok_button.clicked.connect(self.applyRequested)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(auto_button)
        row.addWidget(cancel_button)
        row.addWidget(ok_button)
        return row


class SmoothPanel(QWidget, _OddWindowMixin, _PanelButtonsMixin):
    previewRequested = Signal()
    applyRequested = Signal()
    cancelRequested = Signal()

    def __init__(self, default_window: int, parent=None, *, detached_preview: bool = False) -> None:
        super().__init__(parent)
        self._external_methods: dict[MethodRef, BackgroundMethodSpec] = {}
        self._external = NumericalMethodFields() if detached_preview else None
        self._preview_status = QLabel() if detached_preview else None
        self._default_window = min(self._odd(default_window), 101)
        self.setObjectName("preprocessingPanel")
        self.setMinimumWidth(480)

        self._method = QComboBox()
        i18n.choice(self._method, "Savitzky-Golay", "savgol")
        i18n.choice(self._method, "Moving average", "moving")
        i18n.choice(self._method, "Gaussian", "gaussian")
        self._window = _SliderRow(3, 101, self._default_window)
        self._window.slider.setSingleStep(2)
        self._window.slider.setPageStep(10)
        self._polyorder = QComboBox()
        for order in (2, 3, 4, 5):
            self._polyorder.addItem(str(order), order)
        self._strength = _SliderRow(1, 50, 10)
        i18n.caption(self._strength, "Gaussian sigma x 10; used only for Gaussian smoothing.", "setToolTip")
        self._passes = QComboBox()
        for passes in (1, 2, 3):
            self._passes.addItem(str(passes), passes)

        self._method.currentIndexChanged.connect(self._method_changed)
        self._window.released.connect(self.previewRequested)
        self._strength.released.connect(self.previewRequested)
        self._passes.currentIndexChanged.connect(self.previewRequested)
        self._polyorder.currentIndexChanged.connect(self.previewRequested)

        form = self._form = QFormLayout()
        form.addRow(i18n.label("Function"), self._method)
        form.addRow(i18n.label("Window (points)"), self._window)
        form.addRow(i18n.label("Polynomial order"), self._polyorder)
        form.addRow(i18n.label("Gaussian sigma"), self._strength)
        form.addRow(i18n.label("Passes"), self._passes)

        hint = i18n.label("Small windows preserve narrow Raman bands. Preview is calculated from the spectrum state captured when this panel opened.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #9aa4af;")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        layout.addWidget(i18n.label("Smooth the active Raman spectrum."))
        layout.addLayout(form)
        if self._external is not None:
            layout.addWidget(self._external)
            self._external.changed.connect(self.previewRequested)
        if self._preview_status is not None:
            self._preview_status.setWordWrap(True)
            self._preview_status.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(self._preview_status)
        layout.addWidget(hint)
        layout.addLayout(self._button_row())
        if detached_preview:
            for slider in (self._window.slider, self._strength.slider):
                slider.valueChanged.connect(self._slider_changed)
        self._method_changed(emit_preview=False)

    def _method_changed(self, *_args, emit_preview: bool = True) -> None:
        method = self.method()
        self._polyorder.setEnabled(method == "savgol")
        self._strength.setEnabled(method == "gaussian")
        if self._external is not None:
            spec = self.external_method()
            for widget in (self._window, self._polyorder, self._strength, self._passes):
                self._form.setRowVisible(widget, spec is None)
            self._external.select(spec)
        if emit_preview:
            self.previewRequested.emit()

    def apply_auto(self) -> None:
        blockers = [
            QSignalBlocker(self._method),
            QSignalBlocker(self._window.slider),
            QSignalBlocker(self._polyorder),
            QSignalBlocker(self._strength.slider),
            QSignalBlocker(self._passes),
        ]
        self._method.setCurrentIndex(0)
        self._window.set_value(self._default_window)
        self._polyorder.setCurrentIndex(0)
        self._strength.set_value(10)
        self._passes.setCurrentIndex(0)
        for blocker in blockers:
            blocker.unblock()
        self._method_changed(emit_preview=False)
        self.previewRequested.emit()

    def method(self) -> str:
        return str(self._method.currentData())

    def _slider_changed(self, _value: int) -> None:
        self.set_preview_status("Release the slider to update the preview.", can_apply=False)

    def set_methods(self, methods: tuple[BackgroundMethodSpec, ...]) -> None:
        self._external_methods = {spec.method: spec for spec in methods}
        refresh_method_choices(self._method, 3, methods)
        self._method_changed(emit_preview=False)

    def select_external_method(self, method: MethodRef) -> bool:
        if not select_method_choice(self._method, method):
            return False
        self._method_changed(emit_preview=False)
        return True

    def external_method(self) -> BackgroundMethodSpec | None:
        value = self._method.currentData()
        return self._external_methods.get(value) if isinstance(value, MethodRef) else None

    def external_parameters(self, method: MethodRef) -> dict[str, float | int]:
        if self._external is None:
            raise ValueError("This editor only supports the built-in smoothing methods.")
        return self._external.parameters(method)

    def materialized_preview(self) -> bool:
        return self._preview_status is not None

    def set_preview_status(self, message: str, *, can_apply: bool) -> None:
        if self._preview_status is not None:
            self._preview_status.setText(message)
            self._ok_button.setEnabled(can_apply)

    def window_size(self) -> int:
        return self._odd(self._window.value())

    def polyorder(self) -> int:
        return int(self._polyorder.currentData())

    def gaussian_sigma(self) -> float:
        return max(0.1, self._strength.value() / 10.0)

    def passes(self) -> int:
        return max(1, int(self._passes.currentData()))


class BackgroundRemovalPanel(QWidget, _PanelButtonsMixin):
    previewRequested = Signal()
    applyRequested = Signal()
    cancelRequested = Signal()

    def __init__(self, default_degree: int = 10, parent=None, *, native_preview: bool = False) -> None:
        super().__init__(parent)
        self._default_degree = int(default_degree)
        self.setObjectName("preprocessingPanel")
        self.setMinimumWidth(500)

        self._method = QComboBox()
        i18n.choice(self._method, "Auto (arPLS)", "auto")
        i18n.choice(self._method, "arPLS", "arpls")
        i18n.choice(self._method, "AsLS", "asls")
        i18n.choice(self._method, "SNIP", "snip")
        i18n.choice(self._method, "Rolling ball", "rolling_ball")
        i18n.choice(self._method, "Polynomial", "polynomial")
        i18n.choice(self._method, "Constant floor", "constant")
        self._native_method_count = self._method.count()
        self._external_methods: dict[MethodRef, BackgroundMethodSpec] = {}
        self._external_fields: dict[str, QLineEdit] = {}
        self._external_field_method: MethodRef | None = None
        self._lambda_power = _SliderRow(2, 10, 6)
        self._asymmetry = QDoubleSpinBox()
        self._asymmetry.setRange(0.001, 0.5)
        self._asymmetry.setDecimals(3)
        self._asymmetry.setSingleStep(0.005)
        self._asymmetry.setValue(0.01)
        self._half_window = _SliderRow(2, 300, 40)
        self._degree = _SliderRow(2, 30, self._default_degree)
        self._floor = _SliderRow(0, 40, 15, "%")

        self._method.currentIndexChanged.connect(self._method_changed)
        if native_preview:
            self._lambda_power.released.connect(self._lambda_released)
            self._lambda_power.slider.valueChanged.connect(self._lambda_changed)
        else:
            self._lambda_power.released.connect(self.previewRequested)
        self._asymmetry.editingFinished.connect(self.previewRequested)
        self._half_window.released.connect(self.previewRequested)
        self._degree.released.connect(self.previewRequested)
        self._floor.released.connect(self.previewRequested)

        form = QFormLayout()
        form.addRow(i18n.label("Function"), self._method)
        form.addRow(i18n.label("Smoothness log10(lambda)"), self._lambda_power)
        form.addRow(i18n.label("AsLS asymmetry"), self._asymmetry)
        form.addRow(i18n.label("Half window (points)"), self._half_window)
        form.addRow(i18n.label("Polynomial degree"), self._degree)
        form.addRow(i18n.label("Floor percentile"), self._floor)

        hint = i18n.label("Auto estimates arPLS smoothness from spectrum length. Manual controls are enabled only for methods that use them.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #9aa4af;")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        layout.addWidget(i18n.label("Subtract the background from the active spectrum."))
        layout.addLayout(form)
        layout.addWidget(hint)
        self._external_form = QWidget(self) if native_preview else None
        if self._external_form is not None:
            QFormLayout(self._external_form).setContentsMargins(0, 0, 0, 0)
            self._external_form.hide()
            layout.addWidget(self._external_form)
        self._native_preview_status = QLabel() if native_preview else None
        if self._native_preview_status is not None:
            self._native_preview_status.setTextFormat(Qt.TextFormat.PlainText)
            self._native_preview_status.setWordWrap(True)
            self._native_preview_status.hide()
            layout.addWidget(self._native_preview_status)
        layout.addLayout(self._button_row())
        self._method_changed(emit_preview=False)

    def _method_changed(self, *_args, emit_preview: bool = True) -> None:
        method = self.method()
        self._show_external_fields()
        if self._native_preview_status is not None:
            # One request on a completed drag; keyboard edits still change the value.
            self._lambda_power.slider.setTracking(method != "arpls")
        self._lambda_power.setEnabled(method in {"arpls", "asls"})
        self._asymmetry.setEnabled(method == "asls")
        self._half_window.setEnabled(method in {"snip", "rolling_ball"})
        self._degree.setEnabled(method == "polynomial")
        self._floor.setEnabled(method == "constant")
        if emit_preview:
            self.previewRequested.emit()

    def _lambda_released(self) -> None:
        if self.method() != "arpls":
            self.previewRequested.emit()

    def _lambda_changed(self, _value: int) -> None:
        if self.method() == "arpls":
            self.previewRequested.emit()

    def set_native_preview(self, message: str, *, can_apply: bool) -> None:
        if self._native_preview_status is not None:
            self._native_preview_status.setText(message)
            self._native_preview_status.setVisible(bool(message))
            self._ok_button.setEnabled(can_apply)

    def apply_auto(self) -> None:
        blockers = [
            QSignalBlocker(self._method),
            QSignalBlocker(self._lambda_power.slider),
            QSignalBlocker(self._asymmetry),
            QSignalBlocker(self._half_window.slider),
            QSignalBlocker(self._degree.slider),
            QSignalBlocker(self._floor.slider),
        ]
        self._method.setCurrentIndex(0)
        self._lambda_power.set_value(6)
        self._asymmetry.setValue(0.01)
        self._half_window.set_value(40)
        self._degree.set_value(self._default_degree)
        self._floor.set_value(15)
        for blocker in blockers:
            blocker.unblock()
        self._method_changed(emit_preview=False)
        self.previewRequested.emit()

    def set_background_methods(self, methods: tuple[BackgroundMethodSpec, ...]) -> None:
        # The reference editor uses this panel without the main-window form.
        if self._external_form is None:
            return
        self._external_methods = {spec.method: spec for spec in methods}
        refresh_method_choices(self._method, self._native_method_count, methods)
        self._method_changed(emit_preview=False)

    def external_method(self) -> BackgroundMethodSpec | None:
        selected = self._method.currentData()
        return self._external_methods.get(selected) if isinstance(selected, MethodRef) else None

    def select_external_method(self, method: MethodRef) -> bool:
        if not select_method_choice(self._method, method):
            return False
        self._method_changed(emit_preview=False)
        return True

    def materialized_preview(self) -> bool:
        return self._native_preview_status is not None and (
            self.method() in {"auto", "arpls"} or self.external_method() is not None
        )

    def _show_external_fields(self) -> None:
        if self._external_form is None:
            return
        spec = self.external_method()
        method = spec.method if spec is not None else None
        if method == self._external_field_method:
            return
        self._external_field_method = method
        form = self._external_form.layout()
        self._external_fields.clear()
        while form.rowCount():
            form.removeRow(0)
        for field in spec.parameters if spec is not None else ():
            edit = QLineEdit(str(field.default))
            edit.setObjectName(f"background-parameter-{field.id}")
            odd = " · odd integers only" if field.odd_only else ""
            edit.setToolTip(f"{field.minimum} to {field.maximum}{odd}")
            edit.textChanged.connect(self.previewRequested)
            label = QLabel(field.label)
            label.setTextFormat(Qt.TextFormat.PlainText)
            form.addRow(label, edit)
            self._external_fields[field.id] = edit
        self._external_form.setVisible(bool(self._external_fields))

    def external_parameters(self) -> dict[str, float | int]:
        spec = self.external_method()
        if spec is None:
            raise ValueError("Select an external Background method first.")
        values = {}
        for field in spec.parameters:
            text = self._external_fields[field.id].text()
            try:
                values[field.id] = int(text) if field.kind == "integer" else float(text)
            except ValueError as exc:
                raise ValueError(f"{field.label}: enter a valid {field.kind}.") from exc
        return normalize_parameters(spec.parameters, values)

    def method(self) -> str:
        choice = self._method.currentData()
        return "external" if isinstance(choice, MethodRef) else str(choice)

    def lambda_value(self) -> float | None:
        return None if self.method() == "auto" else 10.0 ** self._lambda_power.value()

    def log10_lambda(self) -> int | None:
        return None if self.method() == "auto" else self._lambda_power.value()

    def asymmetry(self) -> float:
        return float(self._asymmetry.value())

    def half_window(self) -> int:
        return int(self._half_window.value())

    def degree(self) -> int:
        return int(self._degree.value())

    def floor_percentile(self) -> int:
        return int(self._floor.value())


class DespikePanel(QWidget, _OddWindowMixin, _PanelButtonsMixin):
    previewRequested = Signal()
    applyRequested = Signal()
    cancelRequested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("preprocessingPanel")
        self.setMinimumWidth(460)

        self._threshold = QDoubleSpinBox()
        self._threshold.setRange(2.0, 30.0)
        self._threshold.setDecimals(1)
        self._threshold.setSingleStep(0.5)
        self._threshold.setValue(8.0)
        self._max_width = QComboBox()
        for width in range(1, 7):
            self._max_width.addItem(str(width), width)
        self._max_width.setCurrentIndex(1)
        self._median_window = _SliderRow(3, 21, 5)
        self._median_window.slider.setSingleStep(2)
        self._passes = QComboBox()
        for passes in (1, 2, 3):
            self._passes.addItem(str(passes), passes)

        self._threshold.editingFinished.connect(self.previewRequested)
        self._max_width.currentIndexChanged.connect(self.previewRequested)
        self._median_window.released.connect(self.previewRequested)
        self._passes.currentIndexChanged.connect(self.previewRequested)

        form = QFormLayout()
        form.addRow(i18n.label("Noise threshold"), self._threshold)
        form.addRow(i18n.label("Maximum spike width"), self._max_width)
        form.addRow(i18n.label("Median window (points)"), self._median_window)
        form.addRow(i18n.label("Passes"), self._passes)

        hint = i18n.label("Only narrow positive spikes are replaced. Broader Raman bands are preserved.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #9aa4af;")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        layout.addWidget(i18n.label("Remove cosmic-ray and detector spikes."))
        layout.addLayout(form)
        layout.addWidget(hint)
        layout.addLayout(self._button_row())

    def apply_auto(self) -> None:
        blockers = [
            QSignalBlocker(self._threshold),
            QSignalBlocker(self._max_width),
            QSignalBlocker(self._median_window.slider),
            QSignalBlocker(self._passes),
        ]
        self._threshold.setValue(8.0)
        self._max_width.setCurrentIndex(1)
        self._median_window.set_value(5)
        self._passes.setCurrentIndex(0)
        for blocker in blockers:
            blocker.unblock()
        self.previewRequested.emit()

    def threshold(self) -> float:
        return float(self._threshold.value())

    def max_width(self) -> int:
        return int(self._max_width.currentData())

    def median_window(self) -> int:
        return self._odd(self._median_window.value())

    def passes(self) -> int:
        return max(1, int(self._passes.currentData()))
