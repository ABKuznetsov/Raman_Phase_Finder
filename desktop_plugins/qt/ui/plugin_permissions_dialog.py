"""Manage a plugin permission without loading its code."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QLabel, QPlainTextEdit, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from vibrational_finder.ui import language as i18n
from vibrational_finder.interface_model.plugin_permissions import (
    ANALYSIS_KIND_LABELS, PRESENTATION_KIND_LABELS, METHOD_KINDS, permission_rows,
)
from vibrational_finder.plugin_api.custom_analysis import CUSTOM_SLOT
from vibrational_finder.plugin_api.processing import TRANSFORM_SLOT
from vibrational_finder.plugins.package_store import (
    LIVE_PYTHON_ACTIVATIONS, NUMERICAL_WORKER_RUNTIMES, PYTHON_RUNTIME, REFRESH_ANALYSIS_METHODS, REFRESH_PRESENTATION,
    InstalledPlugin, PackageManifest, PluginStore,
)
from vibrational_finder.apps.plugin_access import Access


def numerical_method_roster(manifest: PackageManifest) -> tuple[str, ...]:
    lines = []
    for method in manifest.numerical_methods:
        line = f"{method.label} — {i18n.tr(METHOD_KINDS[method.slot])} ({method.id})"
        if method.slot == CUSTOM_SLOT:
            inputs = ", ".join(f"{port.label} ({port.kind})" for port in method.input_ports) or method.input_kind
            outputs = ", ".join(f"{port.label} ({port.kind})" for port in method.output_ports) or method.output_kind
            line += f" · {inputs} → {outputs}"
        lines.append(line)
    return tuple(lines)


def ask_new_permissions(parent, update):
    """Collect just the additional requests. Cancel leaves the installed build alone."""
    dialog = QDialog(parent)
    dialog.setWindowTitle(i18n.tr("New plugin permissions"))
    layout = QVBoxLayout(dialog)
    title = QLabel(f"{update.info.id} · {update.entry.version} → {update.info.version}\n"
                   + i18n.tr("Select the permissions to grant. Unchecked requests will be denied."))
    title.setTextFormat(Qt.TextFormat.PlainText)
    title.setWordWrap(True)
    layout.addWidget(title)
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    body = QWidget()
    rows = QVBoxLayout(body)
    checks = {}
    for key, label in update.labels.items():
        check = checks[key] = QCheckBox(label)
        rows.addWidget(check)
    rows.addStretch()
    scroll.setWidget(body)
    layout.addWidget(scroll)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
    i18n.standard_buttons(buttons)
    select = QPushButton(i18n.tr("Select all"))
    buttons.addButton(select, QDialogButtonBox.ButtonRole.ActionRole)
    select.clicked.connect(lambda: [box.setChecked(True) for box in checks.values()])
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    dialog.resize(640, min(470, 160 + 34 * len(checks)))
    if dialog.exec() == QDialog.DialogCode.Accepted:
        return {key for key, check in checks.items() if check.isChecked()}
    return None


class PluginPermissionsDialog(QDialog):
    presentationPermissionsChanged = Signal()
    analysisPermissionsChanged = Signal()

    def __init__(
        self, entry: InstalledPlugin, store: PluginStore, parent: QWidget | None = None, *,
        can_activate: bool = False,
    ) -> None:
        super().__init__(parent)
        self.access = Access.load(store, entry, verify_package=True)
        manifest = self.access.info
        self.scope, = manifest.permissions
        worker = manifest.runtime in NUMERICAL_WORKER_RUNTIMES
        self.is_python = manifest.runtime == PYTHON_RUNTIME or worker
        self.has_presentation = bool(manifest.presentation_contributions)
        self.has_analysis = bool(manifest.analysis_contributions)
        self.activates_now = can_activate and entry.enabled and (worker or manifest.activation in LIVE_PYTHON_ACTIVATIONS)
        i18n.caption(self, "Plugin permissions", "setWindowTitle")
        self.resize(500, 220)
        layout = QVBoxLayout(self)
        title = QLabel(f"{manifest.name} {manifest.version}")
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setProperty("uiRole", "sectionTitle")
        layout.addWidget(title)
        if worker:
            explanation = (
                "This approved build runs in a separate process, not a security sandbox. "
                "It can access files and the network with your OS permissions. "
                "Approval applies to all listed methods in this exact build. "
                "Raman verifies the package before activating it, without restarting. "
                "Revoking permission stops new use of these methods immediately."
            )
        elif self.is_python:
            if self.has_presentation or self.has_analysis:
                if manifest.activation in (REFRESH_ANALYSIS_METHODS, REFRESH_PRESENTATION):
                    activation_note = "This enabled, approved build loads when current Raman work finishes."
                    if not entry.enabled:
                        activation_note = "Enable this approved build to load it when current Raman work finishes."
                else:
                    activation_note = "Initially loading this build requires restarting Raman."
                activation_note = (activation_note, "For a build already loaded, these permission changes apply "
                                   "as soon as you save. Blocking a contribution cannot undo Python code already run.")
            elif self.activates_now:
                activation_note = "Saving with permission enabled loads this build as soon as current Raman work finishes."
            else:
                activation_note = "Restart Raman to apply changes."
            explanation = (
                "This is a Python plugin. If allowed, it runs with all of Raman's permissions. "
                "Raman cannot restrict its access to files or the network separately."
            )
        else:
            explanation = (
                "This package has no executable code. Raman supplies only numerical matching features. "
                "It cannot access files, the network, or Gain. Revoking permission stops new use immediately."
            )
        parts = [explanation]
        if self.is_python and not worker:
            parts.extend(activation_note if isinstance(activation_note, tuple) else (activation_note,))
        note = QLabel()
        i18n.watch(note, "explanation", lambda obj: obj.setText(" ".join(i18n.tr(part) for part in parts)))
        note.setWordWrap(True)
        layout.addWidget(note)
        recovery = self.access.suggest_recovery()
        if recovery:
            hint = QLabel(recovery)
            hint.setWordWrap(True)
            layout.addWidget(hint)
        if worker:
            roster = QPlainTextEdit("\n".join(numerical_method_roster(manifest)))
            roster.setObjectName("pluginPermissionMethods")
            i18n.caption(roster, "Methods provided by this build", "setAccessibleName")
            roster.setReadOnly(True)
            roster.setFixedHeight(roster.fontMetrics().lineSpacing() * 5 + 12)
            layout.addWidget(roster)
        self.allow = i18n.caption(QCheckBox(),
            "Allow trusted Python code for this entire build" if worker else
            "Allow trusted Python code to run" if self.is_python else "Allow ranking Match candidates",
        )
        self.allow.setChecked(self.access.values[self.scope])
        layout.addWidget(self.allow)
        self._contribution_checks: dict[tuple[str, str], QCheckBox] = {}
        rows = permission_rows(manifest)
        if rows:
            if self.has_presentation or self.has_analysis:
                details = (
                    "These grants are separate from Python trust and apply only to this exact build. "
                    "They control what Raman shows and which inputs it shares with each contribution."
                )
                if any(item.slot != TRANSFORM_SLOT for item in manifest.analysis_contributions):
                    details += " Analysis inputs are shared only when you request a preview."
            else:
                details = (
                    "The trusted Python grant allows verification on synthetic data. "
                    "Separately choose which methods may process the selected spectrum and where their shortcuts appear."
                )
            description = i18n.label(details)
            description.setWordWrap(True)
            layout.addWidget(description)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setMaximumHeight(260)
            scroll.setMinimumHeight(140)
            panel = QWidget()
            controls = QVBoxLayout(panel)
            for contribution_id, heading, options in rows:
                title = QLabel(heading)
                title.setTextFormat(Qt.TextFormat.PlainText)
                title.setWordWrap(True)
                controls.addWidget(title)
                for permission, label in options:
                    check = i18n.caption(QCheckBox(), label)
                    key = (contribution_id, permission)
                    check.setObjectName(f"pluginPermission.{contribution_id}.{permission}")
                    check.setChecked(self.access.values[key])
                    self._contribution_checks[key] = check
                    controls.addWidget(check)
            scroll.setWidget(panel)
            layout.addWidget(scroll)
            self.resize(550, 485)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        i18n.standard_buttons(buttons)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def accept(self) -> None:
        changed = False
        try:
            self.access.values[self.scope] = self.allow.isChecked()
            self.access.values.update({key: check.isChecked() for key, check in self._contribution_checks.items()})
            changed = self.access.values != self.access.initial
            self.access.apply()
        except (OSError, ValueError, RecursionError) as exc:
            self.status.setText(str(exc))
            return
        finally:
            if changed and self.has_presentation:
                self.presentationPermissionsChanged.emit()
            if changed and self.has_analysis:
                self.analysisPermissionsChanged.emit()
        super().accept()
