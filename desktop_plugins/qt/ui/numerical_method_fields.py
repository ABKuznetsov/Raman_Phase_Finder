"""Host-rendered numeric parameters for an approved processing method."""

from __future__ import annotations

from collections import Counter

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import QComboBox, QFormLayout, QLabel, QLineEdit, QWidget

from vibrational_finder.plugin_api.background import MethodRef, normalize_parameters
from vibrational_finder.plugin_host.background_releases import BackgroundMethodSpec


def select_method_choice(combo: QComboBox, method: MethodRef) -> bool:
    index = next((i for i in range(combo.count()) if combo.itemData(i) == method), -1)
    if index < 0:
        return False
    with QSignalBlocker(combo):
        combo.setCurrentIndex(index)
    return True


def refresh_method_choices(
    combo: QComboBox, native_count: int, methods: tuple[BackgroundMethodSpec, ...],
) -> None:
    selected = combo.currentData()
    labels = [f"{spec.label} ({spec.method.version})" for spec in methods]
    distinct = Counter(label.casefold() for label in labels)
    with QSignalBlocker(combo):
        while combo.count() > native_count:
            combo.removeItem(native_count)
        for label, spec in zip(labels, methods, strict=True):
            method = spec.method
            if distinct[label.casefold()] > 1:
                label += f" — {method.plugin_id} / {method.contribution_id}"
            combo.addItem(label, method)
        combo.setCurrentIndex(next((i for i in range(combo.count()) if combo.itemData(i) == selected), 0))


class NumericalMethodFields(QWidget):
    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.form = QFormLayout(self)
        self.form.setContentsMargins(0, 0, 0, 0)
        self._spec: BackgroundMethodSpec | None = None
        self._fields: dict[str, QLineEdit] = {}
        self.hide()

    def select(self, spec: BackgroundMethodSpec | None) -> None:
        if self._spec == spec:
            return
        self._spec = spec
        self._fields.clear()
        while self.form.rowCount():
            self.form.removeRow(0)
        for field in spec.parameters if spec is not None else ():
            edit = QLineEdit(str(field.default))
            edit.setObjectName(f"processing-parameter-{field.id}")
            odd = " · odd integers only" if field.odd_only else ""
            edit.setToolTip(f"{field.minimum} to {field.maximum}{odd}")
            edit.textChanged.connect(self.changed)
            label = QLabel(field.label)
            label.setTextFormat(Qt.TextFormat.PlainText)
            self.form.addRow(label, edit)
            self._fields[field.id] = edit
        self.setVisible(bool(self._fields))

    def parameters(self, method: MethodRef) -> dict[str, float | int]:
        if self._spec is None or self._spec.method != method:
            raise ValueError("Select an external method first.")
        values = {}
        for field in self._spec.parameters:
            text = self._fields[field.id].text()
            try:
                values[field.id] = int(text) if field.kind == "integer" else float(text)
            except ValueError as exc:
                raise ValueError(f"{field.label}: enter a valid {field.kind}.") from exc
        return normalize_parameters(self._spec.parameters, values)
