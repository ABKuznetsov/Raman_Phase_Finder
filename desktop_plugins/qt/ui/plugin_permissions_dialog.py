"""Manage a plugin permission without loading its code."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QLabel, QPlainTextEdit, QScrollArea, QVBoxLayout, QWidget,
)

from vibrational_finder.ui import language as i18n
from vibrational_finder.plugin_api.analysis import DECONVOLUTION_SLOT, GAIN_SLOT, MATCH_SLOT, QUANTIFICATION_SLOT
from vibrational_finder.plugin_api.background import BASELINE_SLOT
from vibrational_finder.plugin_api.custom_analysis import CUSTOM_SLOT
from vibrational_finder.plugin_api.processing import BAND_DETECTION_SLOT, SMOOTHING_SLOT, TRANSFORM_SLOT
from vibrational_finder.plugin_api.ui import UI_ACTION_SLOT, UI_MENU_SLOT, UI_PANEL_SLOT, UI_PLOT_LAYER_SLOT, UI_WORKSPACE_SLOT
from vibrational_finder.plugin_api.project_storage import PROJECT_PUBLISH, PROJECT_READ, PROJECT_WRITE
from vibrational_finder.plugins.package_store import (
    LIVE_PYTHON_ACTIVATIONS, NUMERICAL_WORKER_RUNTIMES, PYTHON_RUNTIME, REFRESH_ANALYSIS_METHODS, REFRESH_PRESENTATION,
    InstalledPlugin, PackageManifest, PluginStore, read_installed_package,
)
from vibrational_finder.plugins.permissions import (
    ARTIFACT_REFERENCES_READ, DATA_REFERENCE_SET_READ, DATA_SPECTRUM_BLOCK_READ, PLACEMENT_PERMISSIONS,
    RUNTIME_INVOKE, SCIENCE_PERMISSIONS,
    SELECTED_BANDS_READ,
    SELECTED_SPECTRUM_READ, UI_ACTION_INVOKE, UI_PLOT_LAYER_ADD, UI_WORKSPACE_ADD, PermissionStore,
)


_METHOD_KINDS = {BASELINE_SLOT: "Background method", SMOOTHING_SLOT: "Smoothing method",
                 BAND_DETECTION_SLOT: "Band detection method", MATCH_SLOT: "Match scorer",
                 CUSTOM_SLOT: "Scientific analysis"}
ANALYSIS_KIND_LABELS = {
    TRANSFORM_SLOT: "Spectrum transform provider",
    GAIN_SLOT: "Gain provider",
    DECONVOLUTION_SLOT: "Deconvolution provider",
    QUANTIFICATION_SLOT: "Quantification provider",
}
_ANALYSIS_LABELS = {
    TRANSFORM_SLOT: "Share the workflow's input spectrum with this transform",
    GAIN_SLOT: "Share remaining evidence and eligible reference cards with this Gain preview",
    DECONVOLUTION_SLOT: "Share the selected spectrum and fit inputs with this deconvolution preview",
    QUANTIFICATION_SLOT: "Share the selected spectrum and phase inputs with this quantification preview",
}
_PLACEMENT_LABELS = {
    "toolbar.search": "Add a shortcut in the top toolbar",
    "menu.plugins": "Add a shortcut in the Plugins menu",
    "sidebar.processing": "Add a shortcut in the Processing panel",
}
PRESENTATION_KIND_LABELS = {
    UI_ACTION_SLOT: "Command",
    UI_MENU_SLOT: "Command placement",
    UI_PANEL_SLOT: "Panel",
    UI_PLOT_LAYER_SLOT: "Plot layer",
    UI_WORKSPACE_SLOT: "Workspace",
}
_PRESENTATION_LABELS = {
    PLACEMENT_PERMISSIONS["menu.plugins"]: _PLACEMENT_LABELS["menu.plugins"],
    PLACEMENT_PERMISSIONS["toolbar.search"]: _PLACEMENT_LABELS["toolbar.search"],
    PLACEMENT_PERMISSIONS["sidebar.processing"]: "Allow this panel in Raman's interface",
    UI_ACTION_INVOKE: "Allow this command to run",
    SELECTED_SPECTRUM_READ: "Share the selected spectrum with this command",
    SELECTED_BANDS_READ: "Share bands from the selected spectrum with this command",
    ARTIFACT_REFERENCES_READ: "Share available artifact references with this command",
    DATA_SPECTRUM_BLOCK_READ: "Allow this command to read spectrum data blocks from available artifacts",
    PROJECT_PUBLISH: "Add standard scientific results, spectra and maps to the project",
    PROJECT_READ: "Read this plugin’s data in the project",
    PROJECT_WRITE: "Add, replace or delete this plugin’s data in the project",
    DATA_REFERENCE_SET_READ: "Allow this command to read saved reference cards and their lines",
    RUNTIME_INVOKE: "Allow this command to run approved methods on available artifacts",
    UI_PLOT_LAYER_ADD: "Allow this plot layer to be displayed",
    UI_WORKSPACE_ADD: "Allow this workspace to be opened",
}


def numerical_method_roster(manifest: PackageManifest) -> tuple[str, ...]:
    lines = []
    for method in manifest.numerical_methods:
        line = f"{method.label} — {i18n.tr(_METHOD_KINDS[method.slot])} ({method.id})"
        if method.slot == CUSTOM_SLOT:
            inputs = ", ".join(f"{port.label} ({port.kind})" for port in method.input_ports) or method.input_kind
            outputs = ", ".join(f"{port.label} ({port.kind})" for port in method.output_ports) or method.output_kind
            line += f" · {inputs} → {outputs}"
        lines.append(line)
    return tuple(lines)


class PluginPermissionsDialog(QDialog):
    presentationPermissionsChanged = Signal()
    analysisPermissionsChanged = Signal()

    def __init__(
        self, entry: InstalledPlugin, store: PluginStore, parent: QWidget | None = None, *,
        can_activate: bool = False,
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.permissions = PermissionStore(store.root)
        manifest, _ = read_installed_package(entry.path)
        if (manifest.id, manifest.version) != (entry.id, entry.version):
            raise ValueError("Selected plugin metadata does not match the installed version.")
        self.identity = manifest.identity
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
        self.allow.setChecked(self.permissions.allowed(self.identity, self.scope))
        layout.addWidget(self.allow)
        self._contribution_checks: dict[tuple[str, str], QCheckBox] = {}
        scoped_methods = tuple(method for method in manifest.numerical_methods if method.placements is not None)
        rows = []
        for method in scoped_methods:
            options = [(SCIENCE_PERMISSIONS[method.slot], "Allow calculation on the selected spectrum")]
            options.extend((PLACEMENT_PERMISSIONS[target], _PLACEMENT_LABELS[target]) for target in method.placements or ())
            rows.append((method.id, f"{method.label} — {i18n.tr(_METHOD_KINDS[method.slot])}", options))
        for item in manifest.presentation_contributions:
            title = f"{item.label} — {i18n.tr(PRESENTATION_KIND_LABELS[item.slot])}"
            if item.label != item.id:
                title += f" ({item.id})"
            rows.append((item.id, title, [(scope, _PRESENTATION_LABELS[scope]) for scope in item.access]))
        for item in manifest.analysis_contributions:
            title = f"{item.label} — {i18n.tr(ANALYSIS_KIND_LABELS[item.slot])}"
            if item.label != item.id:
                title += f" ({item.id})"
            rows.append((item.id, title, [(scope, _ANALYSIS_LABELS[item.slot]) for scope in item.access]))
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
            current = self.permissions.allowed_contributions(self.identity)
            for contribution_id, heading, options in rows:
                title = QLabel(heading)
                title.setTextFormat(Qt.TextFormat.PlainText)
                title.setWordWrap(True)
                controls.addWidget(title)
                for permission, label in options:
                    check = i18n.caption(QCheckBox(), label)
                    key = (contribution_id, permission)
                    check.setObjectName(f"pluginPermission.{contribution_id}.{permission}")
                    check.setChecked(key in current)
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
            entry = next((item for item in self.store.installed() if item.id == self.identity.plugin_id), None)
            if entry is None or entry.version != self.identity.version:
                raise ValueError("The installed version changed. Reopen its permissions.")
            manifest, _ = read_installed_package(entry.path)
            if manifest.identity != self.identity:
                raise ValueError("The installed file changed. Reopen its permissions.")
            allowed = self.allow.isChecked()
            trust_changed = allowed != self.permissions.allowed(self.identity, self.scope)
            decisions = {key: check.isChecked() for key, check in self._contribution_checks.items()}
            if not allowed:
                self.permissions.set_allowed(self.identity, self.scope, False)
                changed = trust_changed
            if decisions:
                current = self.permissions.allowed_contributions(self.identity)
                self.permissions.set_allowed_contributions(self.identity, decisions)
                changed = changed or any(decision != (key in current) for key, decision in decisions.items())
            if allowed:
                self.permissions.set_allowed(self.identity, self.scope, True)
                changed = changed or trust_changed
        except (OSError, ValueError, RecursionError) as exc:
            self.status.setText(str(exc))
            return
        finally:
            if changed and self.has_presentation:
                self.presentationPermissionsChanged.emit()
            if changed and self.has_analysis:
                self.analysisPermissionsChanged.emit()
        super().accept()
