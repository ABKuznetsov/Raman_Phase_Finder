"""Qt adapter for the shared scalar processing controls."""

from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QSpinBox

from vibrational_finder.interface_model.processing import panel_operation, panel_parameters
from vibrational_finder.ui import language as i18n


class ProcessingForm:
    def __init__(self, section, *, slider=None, sliders=(), defaults=None):
        self.section = section
        self.layout = QFormLayout()
        self.layout.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.widgets = {}
        self._defaults = defaults or {}
        self._scale = {}
        for f in section.fields:
            if f.choices:
                widget = QComboBox()
                widget.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
                widget.setMinimumContentsLength(12)
                for value, label in f.choices:
                    i18n.choice(widget, label, value)
            elif isinstance(f.default, bool):
                widget = i18n.caption(QCheckBox(), f.label)
            elif f.id in sliders:
                scale = self._scale[f.id] = 10 ** f.decimals
                widget = slider(round(f.minimum * scale), round(f.maximum * scale),
                                round(f.default * scale), "%" if f.id == "percentile" else "")
                widget.slider.setSingleStep(round(f.step * scale))
            else:
                widget = QDoubleSpinBox() if f.decimals else QSpinBox()
                if f.decimals:
                    widget.setDecimals(f.decimals)
                widget.setRange(f.minimum, f.maximum)
                widget.setSingleStep(f.step)
            self.widgets[f.id] = widget
            if isinstance(widget, QCheckBox):
                self.layout.addRow(widget)
            else:
                label = i18n.label(f.label)
                label.setWordWrap(True)
                self.layout.addRow(label, widget)
        self.reset()
        if "method" in self.widgets:
            self.widgets["method"].currentIndexChanged.connect(self.update_enabled)

    def reset(self):
        for f in self.section.fields:
            w = self.widgets[f.id]
            value = self._defaults.get(f.id, f.default)
            with QSignalBlocker(w.slider if f.id in self._scale else w):
                if f.choices:
                    w.setCurrentIndex(w.findData(value))
                elif isinstance(w, QCheckBox):
                    w.setChecked(value)
                elif f.id in self._scale:
                    w.set_value(round(value * self._scale[f.id]))
                else:
                    w.setValue(value)
        self.update_enabled()

    def update_enabled(self):
        if "method" in self.widgets:
            method = self.widgets["method"].currentData()
            for f in self.section.fields:
                self.widgets[f.id].setEnabled(f.enabled(method))

    def on_change(self, callback):
        for w in self.widgets.values():
            if isinstance(w, QComboBox):
                w.currentIndexChanged.connect(callback)
            elif isinstance(w, QCheckBox):
                w.toggled.connect(callback)
            elif isinstance(w, (QSpinBox, QDoubleSpinBox)):
                w.valueChanged.connect(callback)
            else:
                w.released.connect(callback)

    def parameters(self):
        values = {}
        for f in self.section.fields:
            w = self.widgets[f.id]
            if f.choices:
                value = w.currentData()
            elif isinstance(w, QCheckBox):
                value = w.isChecked()
            else:
                value = w.value()
                if f.id in self._scale and f.decimals:
                    value /= self._scale[f.id]
                if f.odd and value % 2 == 0:
                    value += 1
            values[f.id] = value
        return panel_parameters(self.section, values)

    def operation(self):
        return panel_operation(self.section, self.parameters())
