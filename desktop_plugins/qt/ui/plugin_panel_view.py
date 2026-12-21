"""Qt renders plugin declarations into forms; providers supply no widgets."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFormLayout, QGroupBox, QLabel, QLineEdit, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from vibrational_finder.ui import language as i18n
from vibrational_finder.plugin_api.background import ParameterSpec, Scalar, normalize_parameters
from vibrational_finder.plugin_api.ui import PanelDescriptor, PanelResultView
from vibrational_finder.plugin_host.presentation_dispatch import PresentationAction


def _plain(text: str) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


class _ParameterForm(QWidget):
    def __init__(self, schema: tuple[ParameterSpec, ...]) -> None:
        super().__init__()
        self._schema = schema
        self._edits = {}
        layout = QFormLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        for field in schema:
            label = _plain(field.label)
            edit = QLineEdit(str(field.default))
            label.setBuddy(edit)
            edit.setToolTip(f"{field.minimum}–{field.maximum}" + ("; odd integers" if field.odd_only else ""))
            layout.addRow(label, edit)
            self._edits[field.id] = edit

    def values(self) -> dict[str, Scalar]:
        values = {}
        for field in self._schema:
            text = self._edits[field.id].text().strip()
            try:
                values[field.id] = int(text) if field.kind == "integer" else float(text)
            except ValueError as exc:
                raise ValueError(f"{field.label}: enter a valid {field.kind}.") from exc
        return normalize_parameters(self._schema, values)


class PluginPanelView(QWidget):
    """Run only declared actions and open host-owned views of saved material."""

    def __init__(
        self, panel: PanelDescriptor, actions: tuple[PresentationAction, ...],
        invoke: Callable[[PresentationAction, dict[str, Scalar]], None],
        show_result: Callable[[PanelResultView], None], *, close: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self.setObjectName("pluginPanelView")
        layout = QVBoxLayout(self)
        title = _plain(panel.title)
        title.setProperty("uiRole", "sectionTitle")
        layout.addWidget(title)
        if isinstance(panel.description, str) and panel.description:
            layout.addWidget(_plain(panel.description[:2000]))
        for action in actions:
            group = QGroupBox(action.descriptor.label.replace("&", "&&"))
            group_layout = QVBoxLayout(group)
            if isinstance(action.descriptor.description, str) and action.descriptor.description:
                group_layout.addWidget(_plain(action.descriptor.description[:2000]))
            form = _ParameterForm(action.descriptor.parameters)
            if action.descriptor.parameters:
                group_layout.addWidget(form)
            button = i18n.caption(QPushButton(), "Run")
            group_layout.addWidget(button)
            error = _plain("")
            error.hide()
            group_layout.addWidget(error)

            def execute(_checked=False, selected=action, edits=form, hint=error):
                try:
                    values = edits.values()
                except ValueError as exc:
                    hint.setText(str(exc))
                    hint.show()
                    return
                hint.hide()
                invoke(selected, values)

            button.clicked.connect(execute)
            layout.addWidget(group)
        for result in panel.result_views[:12] if isinstance(panel.result_views, tuple) else ():
            if not isinstance(result, PanelResultView) or result.renderer not in ("summary", "table", "plot"):
                continue
            if not isinstance(result.title, str):
                continue
            button = QPushButton((result.title[:256] or "View saved result").replace("&", "&&"))
            button.clicked.connect(lambda _checked=False, selected=result: show_result(selected))
            layout.addWidget(button)
        if close is not None:
            button = i18n.caption(QPushButton(), "Close plugin panel")
            button.clicked.connect(close)
            layout.addWidget(button)


def ask_action_parameters(parent: QWidget, action: PresentationAction) -> dict[str, Scalar] | None:
    return ask_plugin_parameters(parent, action.descriptor.label, action.descriptor.parameters)


def ask_plugin_parameters(
    parent: QWidget, title: str, schema: tuple[ParameterSpec, ...], *, note: str = "",
) -> dict[str, Scalar] | None:
    if not schema and not note:
        return {}
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    layout = QVBoxLayout(dialog)
    if note:
        layout.addWidget(_plain(note))
    form = _ParameterForm(schema)
    if schema:
        scroll = QScrollArea(dialog)
        scroll.setWidgetResizable(True)
        scroll.setWidget(form)
        layout.addWidget(scroll)
    error = _plain("")
    layout.addWidget(error)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Run")
    values = None

    def accept():
        nonlocal values
        try:
            values = form.values()
        except ValueError as exc:
            error.setText(str(exc))
            return
        dialog.accept()

    buttons.accepted.connect(accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    dialog.resize(490 if note else 450, min(540, (200 if note else 135) + 34 * len(schema)))
    try:
        return values if dialog.exec() == QDialog.DialogCode.Accepted else None
    finally:
        dialog.deleteLater()
