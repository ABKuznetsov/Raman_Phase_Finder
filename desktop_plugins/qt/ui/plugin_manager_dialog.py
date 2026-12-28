"""Install and configure independently released Raman plugins."""

from __future__ import annotations

from html import escape
from functools import partial
from pathlib import Path
from queue import Empty, SimpleQueue
from tempfile import TemporaryDirectory
from threading import Thread

from PySide6.QtCore import QIODevice, QSaveFile, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication, QPlainTextEdit, QGridLayout, QGroupBox, QRadioButton,
    QCheckBox, QComboBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QMessageBox, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from vibrational_finder.ui.language import caption, headers, watch
from vibrational_finder.interface_model.language import language_plugin, toggle_language, tr
from vibrational_finder.interface_model import plugin_center as center, plugin_author as author
from vibrational_finder.cancellation import current_cancel_event
from vibrational_finder.apps.plugin_access import install_reviewed, review_update
from vibrational_finder.plugin_api.analysis import MATCH_SLOT
from vibrational_finder.plugin_api.background import BASELINE_SLOT
from vibrational_finder.plugin_api.custom_analysis import CUSTOM_SLOT
from vibrational_finder.plugin_api.data import REFERENCE_CODEC_SLOT
from vibrational_finder.plugin_api.processing import BAND_DETECTION_SLOT, SMOOTHING_SLOT
from vibrational_finder.plugin_api.workflow import PIPELINE_SLOT
from vibrational_finder.plugin_host.background_releases import BackgroundReleases
from vibrational_finder.plugins import PEAK_SHAPE, SOURCE, PluginRegistry
from vibrational_finder.plugins.installed_loader import PluginLoadIssue, activate_installed_plugin
from vibrational_finder.plugins.match_ranker import LocalMatchRankers
from vibrational_finder.plugins import github_catalog as github
from vibrational_finder.plugins import retention
from vibrational_finder.plugins.online_catalog import OnlineCatalog, OnlineRelease
from vibrational_finder.plugins.package_store import (
    ANALYSIS_LIVE_SLOTS, LINEAR_MATCH_RUNTIME, LIVE_PYTHON_ACTIVATIONS, NUMERICAL_WORKER_RUNTIMES, PYTHON_RUNTIME,
    REFRESH_ANALYSIS_METHODS, REFRESH_BACKGROUND_METHODS, REFRESH_PRESENTATION,
    InstalledPlugin, PackageManifest, PluginStore, inspect_package, read_installed_manifest,
)
from vibrational_finder.plugins.permissions import PermissionStore, ReleaseIdentity
from vibrational_finder.ui.background_task import BackgroundTaskHandle, BackgroundTaskLane
from vibrational_finder.ui.plugin_permissions_dialog import (
    ANALYSIS_KIND_LABELS, PRESENTATION_KIND_LABELS, PluginPermissionsDialog, ask_new_permissions, numerical_method_roster,
)


_TYPE_NAMES = {
    SOURCE: "Database", PEAK_SHAPE: "Peak shape", "match_ranker": "Match ranking",
    MATCH_SLOT: "Match scorer",
    CUSTOM_SLOT: "Scientific analysis",
    REFERENCE_CODEC_SLOT: "Reference format",
    BASELINE_SLOT: "Background method",
    SMOOTHING_SLOT: "Smoothing method",
    BAND_DETECTION_SLOT: "Band detection method",
    PIPELINE_SLOT: "Workflow",
    **ANALYSIS_KIND_LABELS,
    **PRESENTATION_KIND_LABELS,
}
_LIVE_SELECTION_ACTIONS = (REFRESH_ANALYSIS_METHODS, REFRESH_PRESENTATION)


def _plugin_type(slot: str) -> str:
    return tr(_TYPE_NAMES.get(slot, slot.replace("_", " ").capitalize()))


def _provided_components(manifest: PackageManifest) -> tuple[str, ...]:
    if manifest.runtime in NUMERICAL_WORKER_RUNTIMES:
        return numerical_method_roster(manifest)
    return tuple(f"{_plugin_type(slot)}: {ident}" for slot, ident in manifest.contributions)


def _worker_refresh_action(manifest: PackageManifest | None) -> str:
    if manifest is not None and manifest.runtime in NUMERICAL_WORKER_RUNTIMES:
        return manifest.activation
    return REFRESH_BACKGROUND_METHODS


def _run_catalog_request(results, task):
    try:
        results.put((task(), None))
    except Exception as exc:
        results.put((None, str(exc) or type(exc).__name__))


def _save_bytes(path, payload):
    output = QSaveFile(path)
    if not output.open(QIODevice.OpenModeFlag.WriteOnly):
        raise OSError(output.errorString())
    if output.write(payload) != len(payload):
        message = output.errorString()
        output.cancelWriting()
        raise OSError(message)
    if not output.commit():
        raise OSError(output.errorString())


class PluginAuthorDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.selection = author.SDKSelection()
        self.setWindowTitle(tr(author.TITLE))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        mode = QHBoxLayout()
        self.instructions = QLabel()
        self.instructions.setTextFormat(Qt.TextFormat.PlainText)
        self.instructions.setWordWrap(True)
        self.copy_button = QPushButton(tr("Copy prompt and SDK"))
        self.copy_button.clicked.connect(self.copy_sdk)
        for i, label in enumerate(author.MODES):
            button = QRadioButton(tr(label))
            button.toggled.connect(lambda checked, i=i: checked and self.set_mode(i))
            mode.addWidget(button)
            if not i:
                button.setChecked(True)
        mode.addStretch()
        layout.addLayout(mode)
        layout.addWidget(self.instructions)
        group = QGroupBox(tr("SDK sections"))
        grid = QGridLayout(group)
        self.boxes = {}
        for i, (key, label) in enumerate(zip(self.selection.keys, self.selection.labels)):
            box = self.boxes[key] = QCheckBox(label)
            box.clicked.connect(lambda checked, key=key: self.toggle(key, checked))
            grid.addWidget(box, i % 5, i // 5)
        self.all_box = QCheckBox(tr("10. All sections"))
        self.all_box.clicked.connect(lambda checked: self.toggle("full", checked))
        grid.addWidget(self.all_box, 4, 1)
        layout.addWidget(group)
        options = QHBoxLayout()
        self.count = QLabel()
        options.addWidget(self.count)
        options.addStretch()
        options.addWidget(QLabel(tr("Documentation language")))
        self.language = QComboBox()
        self.language.addItems(self.selection.language_names)
        self.language.setCurrentIndex(author.LANGUAGES.index(self.selection.language))
        self.language.currentIndexChanged.connect(self.change_language)
        options.addWidget(self.language)
        layout.addLayout(options)
        actions = QHBoxLayout()
        actions.addWidget(self.copy_button)
        actions.addStretch()
        close = QPushButton(tr("Close"))
        close.clicked.connect(self.reject)
        actions.addWidget(close)
        self.save_button = QPushButton(tr("Save SDK…"))
        self.save_button.setDefault(True)
        self.save_button.clicked.connect(self.accept)
        actions.addWidget(self.save_button)
        layout.addLayout(actions)
        ready = QGroupBox(tr("Plugin ready"))
        row = QHBoxLayout(ready)
        for label, callback in ((author.ZIP_BUTTON, self.open_zip), (author.CODE_BUTTON, self.paste_code)):
            button = QPushButton(tr(label))
            button.clicked.connect(callback)
            row.addWidget(button)
        layout.addWidget(ready)
        self.toggle("full", False)
        self.resize(max(600, self.minimumSizeHint().width()), self.sizeHint().height())

    def open_zip(self):
        path, _ = QFileDialog.getOpenFileName(self, tr(author.ZIP_BUTTON), "", tr("Plugin ZIP") + " (*.zip *.ZIP)")
        if path and self.parent().install_file(Path(path)):
            self.reject()

    def paste_code(self):
        from vibrational_finder.plugin_host.plugin_source import source_package

        editor = QDialog(self)
        editor.setWindowTitle(tr("Plugin source"))
        box = QVBoxLayout(editor)
        hint = QLabel(tr(author.CODE_HINT))
        hint.setWordWrap(True)
        box.addWidget(hint)
        source = QPlainTextEdit()
        source.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        box.addWidget(source)
        buttons = QHBoxLayout()
        paste = QPushButton(tr("Paste from clipboard"))
        paste.clicked.connect(source.paste)
        buttons.addWidget(paste)
        buttons.addStretch()
        close = QPushButton(tr("Cancel"))
        close.clicked.connect(editor.reject)
        buttons.addWidget(close)

        def build(install):
            try:
                with source_package(source.toPlainText()) as (path, info):
                    if install:
                        if self.parent().install_file(path):
                            editor.accept()
                        return
                    target, _ = QFileDialog.getSaveFileName(
                        editor, tr(author.SAVE_ZIP), f"{info.id}-{info.version}.zip", tr("Plugin ZIP") + " (*.zip)")
                    if target:
                        _save_bytes(target, path.read_bytes())
                        hint.setText(tr("Saved ZIP: {path}").format(path=target))
            except (OSError, ValueError) as exc:
                hint.setText(str(exc))

        hint.setTextFormat(Qt.TextFormat.PlainText)
        for label, install in ((author.SAVE_ZIP, False), (author.REVIEW, True)):
            button = QPushButton(tr(label))
            button.clicked.connect(lambda _, install=install: build(install))
            buttons.addWidget(button)
        box.addLayout(buttons)
        editor.resize(720, 440)
        source.setFocus()
        if editor.exec():
            self.reject()

    def set_mode(self, index):
        self.instructions.setText(tr(author.INSTRUCTIONS[index]))
        self.copy_button.setVisible(index == 0)

    def toggle(self, key, checked):
        self.selection.toggle(key, checked)
        for name, box in self.boxes.items():
            box.setChecked(name in self.selection.selected)
        self.all_box.setChecked(self.selection.all_selected)
        self.count.setText(self.selection.count)
        self.save_button.setEnabled(bool(self.selection.selected))
        self.copy_button.setEnabled(bool(self.selection.selected))
        self.copy_button.setText(tr("Copy prompt and SDK"))

    def change_language(self, index):
        self.selection.language = author.LANGUAGES[index]
        self.copy_button.setText(tr("Copy prompt and SDK"))

    def copy_sdk(self):
        try:
            QApplication.clipboard().setText(self.selection.prompt())
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, self.windowTitle(), tr("Could not copy SDK: {error}").format(error=exc))
        else:
            self.copy_button.setText(tr("Prompt and SDK copied"))


class PluginManagerDialog(QDialog):
    pluginChanged = Signal(str, str)
    presentationPermissionsChanged = Signal()
    analysisPermissionsChanged = Signal()

    def __init__(
        self, store: PluginStore, parent: QWidget | None = None, *,
        registry: PluginRegistry | None = None, issues: tuple[PluginLoadIssue, ...] = (),
        when_idle=None, validate_activation=None, online_catalog: OnlineCatalog | None = None,
        background_releases: BackgroundReleases | None = None, background_lane: BackgroundTaskLane | None = None,
    ) -> None:
        super().__init__(parent)
        self.store = store
        self.permissions = PermissionStore(store.root)
        self.registry = registry if registry is not None else PluginRegistry()
        self.when_idle = when_idle
        self.validate_activation = validate_activation
        self.background_releases = background_releases if background_releases is not None else BackgroundReleases()
        self._background_lane = background_lane if background_lane is not None else BackgroundTaskLane()
        self._background_activations: dict[str, BackgroundTaskHandle] = {}
        self._background_jobs: set[BackgroundTaskHandle] = set()
        self._catalog_error = ""
        try:
            self._online_catalog = online_catalog if online_catalog is not None else OnlineCatalog.from_environment()
        except ValueError as exc:
            self._online_catalog = None
            self._catalog_error = str(exc)
        self._online_handle = None
        self._online_timer = QTimer(self)
        self._online_timer.setInterval(50)
        self._online_timer.timeout.connect(self._poll_online)
        self.finished.connect(self._cancel_online)
        self.issues = {issue.plugin_id: issue.message for issue in issues if not issue.permission_denied}
        self.pending_activations: dict[str, ReleaseIdentity] = {}
        self.entries: tuple[InstalledPlugin, ...] = ()
        self.manifests: dict[str, PackageManifest] = {}
        self._updates = None
        caption(self, "Plugin center", "setWindowTitle")
        self.resize(970, 490)
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        layout.addLayout(top)
        self.language = QComboBox()
        self.language.addItems(["English", "Русский"])
        self.language.activated.connect(self._choose_language)
        self.table = QTableWidget(0, 5)
        columns = center.COLUMNS
        self.table.setHorizontalHeaderLabels(columns)
        headers(self.table, columns)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column, width in ((1, 82), (2, 142), (3, 160), (4, 168)):
            self.table.setColumnWidth(column, width)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.itemSelectionChanged.connect(self._selection_changed)
        if self.registry.installed_version("raman-libraries") and hasattr(parent, "_show_source_settings"):
            libraries = QHBoxLayout()
            button = caption(QPushButton(), "Additional Raman databases")
            button.setObjectName("ramanLibrariesButton")
            button.clicked.connect(self.accept)
            self.accepted.connect(lambda: parent._show_source_settings(plugins=True))
            libraries.addWidget(button)
            libraries.addWidget(QLabel("WURM · Oulu CRD · OpenSpecy"))
            libraries.addStretch()
            layout.addLayout(libraries)
        layout.addWidget(self.table)
        self.details = QLabel()
        self.details.setTextFormat(Qt.TextFormat.PlainText)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.details.setWordWrap(True)
        layout.addWidget(self.details)
        self.online_button = caption(QPushButton(), "Check for updates…")
        self.online_button.clicked.connect(self._check_online)
        sdk_export_button = caption(QPushButton(), "Create your own plugin")
        sdk_export_button.setObjectName("pluginSdkExportButton")
        sdk_export_button.clicked.connect(self._save_plugin_sdk)
        actions = QHBoxLayout()
        for label, action, attribute in (
            ("Install from file…", self._choose_file, "install_button"),
            ("Update from file…", self._choose_update, "update_button"),
            ("Permissions…", self._permissions, "permissions_button"),
            ("Disable", self._toggle, "toggle_button"),
            ("Roll back", self._rollback, "rollback_button"),
            ("Remove…", self._remove, "remove_button"),
        ):
            button = caption(QPushButton(), label)
            button.clicked.connect(action)
            (top if attribute in ("install_button", "update_button") else actions).addWidget(button)
            setattr(self, attribute, button)
        self.install_button.setProperty("uiRole", "primary")
        top.addWidget(self.online_button)
        self.sources_button = caption(QPushButton(), "Repositories…")
        self.sources_button.clicked.connect(self._repositories)
        self.sources_button.setVisible(isinstance(self._online_catalog, github.GitHubCatalog))
        top.addWidget(self.sources_button)
        top.addStretch()
        top.addWidget(caption(QLabel(), "Language"))
        self.language.setMinimumWidth(130)
        top.addWidget(self.language)
        actions.addWidget(sdk_export_button)
        actions.addStretch()
        close = caption(QPushButton(), "Close")
        close.clicked.connect(self.close)
        actions.addWidget(close)
        layout.addLayout(actions)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self._language_busy = False
        watch(self, "plugins", lambda dialog: dialog._refresh())

    def showEvent(self, event):
        super().showEvent(event)
        if self._online_handle is None and hasattr(center, "automatic_checks") and center.automatic_checks():
            self._check_online(automatic=True)

    def _installed(
        self, *, strict_for: PluginStore | None = None,
    ) -> tuple[tuple[InstalledPlugin, ...], tuple[str, ...]]:
        entries = []
        errors = []
        for label, store in (("Plugin store", self.store), ("Background plugin store", self.background_releases.store)):
            try:
                entries.extend(store.installed())
            except (OSError, ValueError, RecursionError) as exc:
                if store is strict_for:
                    raise
                errors.append(f"{label}: {exc}")
        return tuple(sorted(entries, key=lambda entry: entry.id)), tuple(errors)

    def _store_for(self, entry: InstalledPlugin) -> PluginStore:
        worker_store = self.background_releases.store
        return worker_store if entry.path.parent.parent in (worker_store.root, worker_store.shared_root) else self.store

    def _has_presentation(self, plugin_id: str, manifest: PackageManifest | None) -> bool:
        return bool(manifest and manifest.presentation_contributions) or any(
            entry.plugin_id == plugin_id
            for slot in PRESENTATION_KIND_LABELS for entry in self.registry.contributions(slot)
        )

    def _has_analysis(self, plugin_id: str, manifest: PackageManifest | None) -> bool:
        return bool(manifest and manifest.analysis_contributions) or any(
            entry.plugin_id == plugin_id and bool(entry.requested_access)
            for slot in ANALYSIS_LIVE_SLOTS for entry in self.registry.contributions(slot)
        )

    def _refresh(self, message: str = "", *, focus_id: str | None = None) -> None:
        language_selected = self._language_selected() and focus_id is None
        qt_selected = self._qt_selected() and focus_id is None
        selected = self._selected()
        focus_id = focus_id or (selected.id if selected is not None else None)
        entries, store_errors = self._installed()
        active_background = {
            spec.method.plugin_id: spec.method.version for spec in self.background_releases.activated_methods()
        }
        usable_background = {spec.method.plugin_id for spec in self.background_releases.available()}
        self.table.blockSignals(True)
        try:
            self.entries = entries
            self.manifests = {}
            self.table.setRowCount(0)
            self.table.setRowCount(len(entries) + 2)
            focused_row = len(entries) + 1 if qt_selected else len(entries) if language_selected else 0
            for row, entry in enumerate(entries):
                store = self._store_for(entry)
                background = store is self.background_releases.store
                active = active_background.get(entry.id) if background else self.registry.installed_version(entry.id)
                permissions = PermissionStore(store.root) if background else self.permissions
                manifest = None
                metadata_error = ""
                try:
                    manifest = read_installed_manifest(entry.path)
                    if (manifest.id, manifest.version) != (entry.id, entry.version):
                        raise ValueError("Plugin metadata does not match the installed version.")
                    self.manifests[entry.id] = manifest
                except (OSError, ValueError, RecursionError) as exc:
                    metadata_error = str(exc)
                    manifest = None
                issue = metadata_error or self.issues.get(entry.id)
                allowed = manifest is not None and all(
                    permissions.allowed(manifest.identity, scope) for scope in manifest.permissions
                )
                scoped_grants = (
                    permissions.allowed_contributions(manifest.identity)
                    if manifest is not None and allowed and entry.enabled and active == entry.version
                    and (manifest.presentation_contributions or manifest.analysis_contributions)
                    else frozenset()
                )
                data_only = manifest is not None and manifest.runtime == LINEAR_MATCH_RUNTIME
                if data_only:
                    active = None
                    if entry.enabled and allowed:
                        try:
                            LocalMatchRankers(self.store).resolve(manifest.identity)
                            issue = ""
                        except (OSError, ValueError, RecursionError) as exc:
                            issue = str(exc) or "The Match model could not be read."
                if not entry.enabled:
                    if active and self._has_presentation(entry.id, manifest):
                        detail = "UI disabled · code still loaded"
                    elif active and self._has_analysis(entry.id, manifest):
                        detail = "Analysis disabled · code still loaded"
                    else:
                        detail = "Disable pending restart" if active else "Disabled"
                elif manifest is not None and not allowed:
                    if active is None:
                        detail = "Permission required"
                    elif active == entry.version and manifest.presentation_contributions:
                        detail = "UI blocked · code still loaded"
                    elif active == entry.version and manifest.analysis_contributions:
                        detail = "Analysis blocked · code still loaded"
                    else:
                        detail = "Block pending restart" if active == entry.version else "New version needs permission"
                elif issue:
                    detail = "Load error"
                elif data_only:
                    detail = "Available for Match"
                elif manifest is not None and self.pending_activations.get(entry.id) == manifest.identity:
                    detail = "Checking build…" if background else "Waiting for current work"
                elif manifest is not None and (background or manifest.activation in LIVE_PYTHON_ACTIVATIONS) and active != entry.version:
                    detail = "Ready for live activation"
                elif active is None:
                    detail = "Activation pending restart"
                elif active != entry.version:
                    detail = "Update pending restart"
                elif background and entry.id not in usable_background:
                    detail = "Active · method permissions required"
                elif manifest is not None and manifest.presentation_contributions and not any(
                    (item.id, scope) in scoped_grants
                    for item in manifest.presentation_contributions for scope in item.access
                ):
                    detail = "Active · UI permissions required"
                elif manifest is not None and manifest.analysis_contributions and not any(
                    (item.id, scope) in scoped_grants
                    for item in manifest.analysis_contributions for scope in item.access
                ):
                    detail = "Active · analysis permissions required"
                else:
                    detail = "Active"
                kinds = ", ".join(dict.fromkeys(_plugin_type(slot) for slot, _ in manifest.contributions)) if manifest else ""
                update = center.available_version(self._updates, entry.id, entry.version)
                description = " · ".join(filter(None, (kinds, active, tr(detail), issue)))
                self._plugin_row(row, manifest.name if manifest else entry.id, entry.enabled,
                                 center.permissions_text(manifest, permissions), entry.version, update,
                                 description, editable=manifest is not None)
                if entry.id == focus_id:
                    focused_row = row
            pack = language_plugin()
            self.language.setCurrentIndex(int(pack.enabled))
            self._plugin_row(len(entries), pack.name, pack.enabled, tr("Built in") if pack.installed else "—",
                             pack.version if pack.installed else "—",
                             center.available_version(self._updates, pack.id, pack.version), pack.description)
            version = center.qt_version()
            self._plugin_row(len(entries)+1, "Raman · Qt", center.qt_enabled(),
                             tr("Built in") if version != "—" else "—", version, center.available_version(self._updates, "raman.qt", version),
                             tr("The desktop interface changes on the next launch."))
            if focused_row >= 0:
                self.table.selectRow(focused_row)
        finally:
            self.table.blockSignals(False)
        listed = {entry.id for entry in entries}
        unlisted_issues = " · ".join(issue for ident, issue in self.issues.items() if ident not in listed)
        notices = " · ".join(filter(None, (tr(message), *store_errors, unlisted_issues)))
        self.status.setText(notices)
        self._selection_changed()

    def _plugin_row(self, row, name, enabled, grants, version, update, description, *, editable=False):
        for col, text in enumerate((name, "", grants, version, update)):
            cell = QTableWidgetItem(text)
            cell.setToolTip(description)
            if col:
                cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row, col, cell)

        def invoke(command):
            self.table.setCurrentCell(row, 0)
            command()

        holder = QWidget()
        box = QHBoxLayout(holder)
        box.setContentsMargins(0, 0, 0, 0)
        check = QCheckBox()
        check.setChecked(enabled)
        check.setAccessibleName(name)
        check.clicked.connect(lambda: invoke(self._toggle))
        box.addWidget(check, 0, Qt.AlignmentFlag.AlignCenter)
        self.table.setCellWidget(row, 1, holder)
        if editable:
            button = QPushButton(grants + "…")
            button.clicked.connect(lambda: invoke(self._permissions))
            self.table.setCellWidget(row, 2, button)

    def _choose_language(self, index):
        if index != int(language_plugin().enabled) and not self._language_busy:
            toggle_language(lambda ms, fn: QTimer.singleShot(ms, self, fn),
                            self.status.setText, self._language_progress)
        self.language.setCurrentIndex(int(language_plugin().enabled))

    def _qt_selected(self):
        return self.table.currentRow() == len(self.entries) + 1 and bool(self.table.selectedItems())

    def _language_selected(self):
        return self.table.currentRow() == len(self.entries) and bool(self.table.selectedItems())

    def _language_progress(self, busy):
        self._language_busy = busy
        self.language.setEnabled(not busy)
        self.status.setText(tr("Preparing Russian translation…") if busy else "")
        self._selection_changed()

    def _selected(self) -> InstalledPlugin | None:
        row = self.table.currentRow()
        return self.entries[row] if 0 <= row < len(self.entries) and self.table.selectedItems() else None

    def _selection_changed(self) -> None:
        entry = self._selected()
        self.update_button.setEnabled(entry is not None)
        self.permissions_button.setEnabled(entry is not None and entry.id in self.manifests)
        pack = language_plugin() if self._language_selected() else None
        qt = self._qt_selected()
        self.toggle_button.setEnabled(qt or entry is not None or (pack is not None and not self._language_busy))
        enabled = center.qt_enabled() if qt else entry is not None and entry.enabled
        self.toggle_button.setText(pack.action if pack else tr("Disable" if enabled else "Enable"))
        self.remove_button.setEnabled(entry is not None)
        self.rollback_button.setEnabled((entry is not None and entry.previous is not None) or
                                        center.can_restore("qt" if qt else "ru" if pack else None))
        manifest = self.manifests.get(entry.id) if entry else None
        if qt:
            self.details.setText(tr("Qt and Russian are included. Qt may require additional Python libraries.") +
                                 " " + tr("The desktop interface changes on the next launch."))
        elif pack:
            self.details.setText(pack.description)
        elif manifest is None:
            self.details.clear()
        else:
            components = ", ".join(_provided_components(manifest))
            self.details.setText(
                self.table.item(self.table.currentRow(), 0).toolTip() + "\n"
                + f"ID: {entry.id}  ·  {tr('Declared author')}: {manifest.author}  ·  {tr('Plugin API')}: {manifest.api_version}"
                + (f"\n{tr('Installed build provides')}: {components}" if components else ""),
            )

    def _choose_file(self) -> None:
        self._choose_plugin_file()

    def _choose_update(self) -> None:
        entry = self._selected()
        if entry is not None:
            self._choose_plugin_file(expected_id=entry.id)

    def _choose_plugin_file(self, *, expected_id: str | None = None) -> None:
        title = tr("Install Raman plugin") if expected_id is None else tr("Update Raman plugin")
        path, _filter = QFileDialog.getOpenFileName(self, title, "", tr("Raman plugin ZIP archives") + " (*.zip *.ZIP)")
        if path:
            self.install_file(Path(path), expected_id=expected_id)

    def _save_plugin_sdk(self) -> None:
        from vibrational_finder.plugin_host.author_sdk import render_plugin_author_sdk, sdk_filename

        dialog = PluginAuthorDialog(self)
        if not dialog.exec():
            return
        selection = dialog.selection
        filename = sdk_filename(selection.selected)
        path, _filter = QFileDialog.getSaveFileName(
            self, tr("Save Raman plugin SDK"), filename, tr("Text files") + " (*.txt)",
        )
        if not path:
            return

        try:
            payload = render_plugin_author_sdk(selection.selected, language=selection.language).encode("utf-8")
            _save_bytes(path, payload)
        except (OSError, ValueError) as exc:
            self.status.setText(tr("Could not save plugin SDK: {error}").replace("{error}", str(exc)))
        else:
            self.status.setText(tr("Saved plugin SDK to {path}").replace("{path}", str(path)))

    def _repositories(self):
        try:
            urls, ok = QInputDialog.getMultiLineText(
                self, tr("Repositories…"), tr(center.SOURCE_HINT), github.source_text())
            if ok:
                github.save_sources(urls)
                self._updates = None
                self._check_online()
        except (ValueError, OSError) as exc:
            self.status.setText(str(exc))

    def _check_online(self, *, automatic=False) -> None:
        catalog = self._online_catalog
        if catalog is None:
            error = self._catalog_error or tr("Online catalog unavailable: no trusted catalog configured, or offline mode is active.")
            if hasattr(center, "CatalogVersions"):
                self._show_versions(center.CatalogVersions({}, {}, (error,)))
            self.status.setText(error)
            return
        message = tr("Checking plugin catalog…")
        # Qt can be updated independently of the host.
        if not hasattr(center, "display_versions"):
            self._start_online(message, catalog.check, self._select_online_release)
            return
        self._start_online(message, partial(center.display_versions, catalog, automatic=automatic),
                           self._show_versions if automatic else self._select_online_release)

    def _show_versions(self, versions):
        self._updates = versions
        ids = [entry.id for entry in self.entries] + ["raman.ru", "raman.qt"]
        for row, ident in enumerate(ids):
            current = self.table.item(row, 3).text()
            self.table.item(row, 4).setText(center.available_version(versions, ident, current))
        if self.status.text() == tr("Checking plugin catalog…") or versions.errors:
            self.status.setText("\n".join(versions.errors))

    def _start_online(self, message, task, complete) -> None:
        if self._online_handle is not None:
            return
        results = SimpleQueue()
        self._online_handle = results, complete
        self.sources_button.setEnabled(False)
        self.online_button.setEnabled(False)
        self.status.setText(message)
        # A network operation never owns a QWidget and cannot keep Raman open.
        Thread(target=_run_catalog_request, args=(results, task), daemon=True, name="Raman plugin catalog").start()
        self._online_timer.start()

    def _cancel_online(self, *_args) -> None:
        self._online_timer.stop()
        self._online_handle = None
        self.sources_button.setEnabled(True)
        self.online_button.setEnabled(True)

    def _poll_online(self) -> None:
        if self._online_handle is None:
            return
        queue, complete = self._online_handle
        try:
            result, error = queue.get_nowait()
        except Empty:
            return
        self._cancel_online()
        if error is not None:
            self.status.setText(error)
        else:
            try:
                complete(result)
            except (OSError, ValueError, RecursionError) as exc:
                self.status.setText(str(exc))

    def _select_online_release(self, releases) -> None:
        entries, _errors = self._installed()
        installed = center.installed_versions(entries)
        if isinstance(releases, tuple):
            self._updates = latest = center.latest_releases(releases)
            self._refresh()
            result = self._online_catalog
        else:
            self._show_versions(releases)
            latest = releases.latest
            result = releases
        newest = center.offers(latest, installed)
        if not newest:
            self.status.setText(center.catalog_status(result))
            return
        self.status.setText("\n".join(getattr(result, "errors", ())))
        choice = {center.catalog_label(item, installed): item
                  for item in sorted(newest, key=lambda item: (item.name.casefold(), item.id))}
        name, ok = QInputDialog.getItem(
            self, tr("Plugin center"), tr("Choose a plugin to download"), list(choice), 0, False,
        )
        if not ok or name not in choice:
            self.status.setText(tr("No plugin downloaded."))
            return
        release = choice[name]
        catalog = self._online_catalog

        def download():
            with TemporaryDirectory(prefix="raman-plugin-download-") as directory:
                path = Path(directory) / "plugin.zip"
                return catalog.download(release, path).read_bytes()

        def stage(payload: bytes):
            with TemporaryDirectory(prefix="raman-plugin-install-") as directory:
                path = Path(directory) / "plugin.zip"
                path.write_bytes(payload)
                if release.id in github.DESKTOP:
                    if QMessageBox.question(self, tr("Plugin center"), center.catalog_label(release, installed)
                            + "\n" + tr("Apply this plugin after restart?"),
                            QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
                        if not github.activate(release, path, ask=self._ask_keep):
                            return
                        self._finish_zip(release, path)
                        self._refresh(tr("Restart Raman to apply the plugin change."))
                else:
                    self.install_file(path, online_release=release)

        self._start_online(tr("Downloading plugin…"), download, stage)

    def _ask_keep(self, prompt):
        answer = QMessageBox.question(self, tr("Plugins"), prompt,
                                      QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel, QMessageBox.Yes)
        return None if answer == QMessageBox.Cancel else answer == QMessageBox.Yes

    def _finish_zip(self, release, path):
        retention.finish_download(release, path, lambda prompt: QMessageBox.question(
            self, tr("Plugins"), prompt, QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes)

    def install_file(
        self, path: Path, *, expected_id: str | None = None, online_release: OnlineRelease | None = None,
    ) -> bool:
        """Preview package metadata and install only after manual confirmation."""
        try:
            preview = inspect_package(path)
            manifest = preview.manifest
            if expected_id is not None and manifest.id != expected_id:
                raise ValueError(f'This file is for "{manifest.id}", not the selected plugin "{expected_id}".')
            background = manifest.runtime in NUMERICAL_WORKER_RUNTIMES
            store = self.background_releases.store if background else self.store
            entries, _errors = self._installed(strict_for=store)
            matching = tuple(entry for entry in entries if entry.id == manifest.id)
            if any(self._store_for(entry) is not store for entry in matching):
                raise ValueError("An existing plugin with this ID uses another runtime.")
            current = matching[0] if matching else None
            if online_release is not None:
                if (manifest.id, manifest.version, preview.sha256) != (
                    online_release.id, online_release.version, online_release.sha256,
                ):
                    raise ValueError("The ZIP no longer matches the verified online release.")
                if current is not None and center.stable_version(manifest.version) <= center.stable_version(current.version):
                    raise ValueError("This online version is already installed or older.")
            if expected_id is not None and current is None:
                raise ValueError("The selected plugin is no longer installed.")
            if current is None:
                prompt = tr("Install <b>{plugin}</b>?").replace("{plugin}", escape(f"{manifest.name} {manifest.version}"))
                result = "Installed"
            elif manifest.version != current.version:
                prompt = (tr("Update <b>{name}</b> from {old} to {new}?")
                          .replace("{old}", escape(current.version)).replace("{new}", escape(manifest.version))
                          .replace("{name}", escape(manifest.name)))
                result = "Update staged for"
            elif expected_id is not None:
                raise ValueError(f"Version {manifest.version} is already installed. Select a different version.")
            else:
                prompt = tr("Reinstall <b>{plugin}</b>?").replace("{plugin}", escape(f"{manifest.name} {manifest.version}"))
                result = "Installed"
            components = ", ".join(_provided_components(manifest))
            update = review_update(store, current, manifest, online_release.source if online_release else "")
            caution = ("Python plugins are blocked until you grant permission for this build."
                       if manifest.runtime in (PYTHON_RUNTIME, *NUMERICAL_WORKER_RUNTIMES) else
                       "This data-only model can rank Match only after you grant permission.")
            message = (
                f"<p>{prompt}</p>"
                f"<p>{tr('Declared author (not verified)')}: {escape(manifest.author)}<br>"
                + (escape(online_release.url) if online_release else f"{tr('File')}: {escape(str(path))}")
                + f"<br>{tr('Provides')}: {escape(components)}</p>"
                + "<p>" + escape(update.notice if update else tr(caution)).replace("\n", "<br>") + "</p>"
            )
            if store.shared_root:
                message += "<p>" + tr("The files will be installed for all users. Each user manages permissions separately.") + "</p>"
            reply = QMessageBox.question(
                self, tr("Update plugin") if current is not None else tr("Install plugin"), message,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return False
            approved = set()
            if update and update.requested:
                approved = ask_new_permissions(self, update)
                if approved is None:
                    return False
            keep = retention.previous_build(store, current, manifest.version, self._ask_keep)
            if keep is None:
                return False
            self._cancel_background_activation(manifest.id)
            entry = install_reviewed((self.store, self.background_releases.store), path, preview,
                                     expected_id=expected_id, keep_previous=keep, update=update, approved=approved)
            if online_release:
                github.remember(online_release)
                self._finish_zip(online_release, path)
        except (OSError, ValueError, RecursionError) as exc:
            error = "Could not update plugin: {error}" if expected_id else "Could not install plugin: {error}"
            self.status.setText(tr(error).replace("{error}", str(exc)))
            return False
        authorized = PermissionStore(store.root).allowed(manifest.identity, manifest.permissions[0])
        if authorized:
            next_step = ("Restart Raman to apply the plugin change."
                         if manifest.runtime == PYTHON_RUNTIME and manifest.activation not in LIVE_PYTHON_ACTIVATIONS
                         else "Permissions saved.")
        elif background or manifest.activation in LIVE_PYTHON_ACTIVATIONS:
            next_step = "Review Permissions to activate this version without restarting."
        elif manifest.runtime == PYTHON_RUNTIME:
            next_step = "Restart Raman to apply after granting permission."
        else:
            next_step = "Grant Match permission to make this model available."
        self.issues.pop(entry.id, None)
        if not background:
            self.pending_activations.pop(entry.id, None)
        if not background and self._has_presentation(entry.id, manifest):
            self.presentationPermissionsChanged.emit()
        if not background and self._has_analysis(entry.id, manifest):
            self.analysisPermissionsChanged.emit()
        self._refresh(f"{tr(result)} {manifest.name} {entry.version}. {tr(next_step)}", focus_id=entry.id)
        if entry.enabled and authorized:
            if background:
                self._queue_background_activation(manifest)
            elif manifest.runtime == LINEAR_MATCH_RUNTIME:
                self.pluginChanged.emit("match_ranker", entry.id)
            elif manifest.activation in LIVE_PYTHON_ACTIVATIONS:
                self._queue_python_activation(manifest)
        return True

    def _update_selection(self, operation, message: str) -> bool:
        entry = self._selected()
        if entry is None:
            return False
        try:
            operation(entry)
        except (OSError, ValueError, KeyError) as exc:
            self._refresh(tr("Could not change plugin: {error}").replace("{error}", str(exc)))
            return False
        self._refresh(message)
        return True

    def _toggle(self) -> None:
        if self._qt_selected():
            try:
                notice = center.toggle_qt()
            except (OSError, ValueError) as exc:
                self._refresh(str(exc))
                return
            self._refresh()
            if notice:
                QMessageBox.information(self, tr("Shell"), notice)
            return
        if self._language_selected():
            if not self._language_busy:
                toggle_language(lambda ms, fn: QTimer.singleShot(ms, self, fn),
                                self.status.setText, self._language_progress)
            return
        entry = self._selected()
        if entry is None:
            return
        store = self._store_for(entry)
        manifest = self.manifests.get(entry.id) if entry else None
        if store is self.background_releases.store:
            def toggle_background(entry):
                self._cancel_background_activation(entry.id)
                store.set_enabled(entry.id, not entry.enabled)
                self.pluginChanged.emit(_worker_refresh_action(manifest), entry.id)
                if not entry.enabled and manifest is not None:
                    self._queue_background_activation(manifest)

            self._update_selection(toggle_background, "Worker method state changed.")
            return
        presentation = self._has_presentation(entry.id, manifest)
        analysis = self._has_analysis(entry.id, manifest)

        def toggle_ordinary(selected):
            store.set_enabled(selected.id, not selected.enabled)
            self.pending_activations.pop(selected.id, None)
            if presentation:
                self.presentationPermissionsChanged.emit()
            if analysis:
                self.analysisPermissionsChanged.emit()

        live_selection = manifest is not None and manifest.activation in _LIVE_SELECTION_ACTIONS
        if presentation and entry.enabled:
            status = "Plugin UI disabled. Restart Raman to unload Python code."
        elif analysis and entry.enabled:
            status = "Analysis methods disabled. Restart Raman to unload Python code."
        elif live_selection:
            status = "Plugin enabled. Unapproved builds need permission."
        elif presentation or analysis:
            status = "Plugin enabled. Restart Raman if this build is not already loaded."
        elif manifest is None or manifest.runtime == PYTHON_RUNTIME:
            status = "Restart Raman to apply the change."
        else:
            status = "Plugin state changed."
        if self._update_selection(toggle_ordinary, status) and not entry.enabled and live_selection and manifest is not None:
            self._queue_python_activation(manifest)

    def _permissions(self) -> None:
        entry = self._selected()
        if entry is None:
            return
        store = self._store_for(entry)
        background = store is self.background_releases.store
        try:
            active_versions = {spec.method.plugin_id: spec.method.version
                               for spec in self.background_releases.activated_methods()} if background else {}
            active_version = active_versions.get(entry.id) if background else self.registry.installed_version(entry.id)
            dialog = PluginPermissionsDialog(
                entry, store, self, can_activate=active_version != entry.version,
            )
        except (OSError, ValueError, RecursionError) as exc:
            self.status.setText(tr("Could not open permissions: {error}").replace("{error}", str(exc)))
            return
        dialog.presentationPermissionsChanged.connect(self.presentationPermissionsChanged.emit)
        dialog.analysisPermissionsChanged.connect(self.analysisPermissionsChanged.emit)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if background:
            self._cancel_background_activation(entry.id)
            self.issues.pop(entry.id, None)
            self.pluginChanged.emit(_worker_refresh_action(self.manifests.get(entry.id)), entry.id)
            self._refresh("Permissions saved.", focus_id=entry.id)
            manifest = self.manifests.get(entry.id)
            if (dialog.activates_now and dialog.allow.isChecked() and manifest is not None
                    and manifest.identity == dialog.identity):
                self._queue_background_activation(manifest)
            return
        allowed = dialog.allow.isChecked()
        manifest = self.manifests.get(entry.id)
        if (dialog.activates_now and allowed and manifest is not None and manifest.identity == dialog.identity
                and self._queue_python_activation(manifest)):
            return
        if not allowed:
            self.pending_activations.pop(entry.id, None)
        if (dialog.has_presentation or dialog.has_analysis) and allowed and active_version != entry.version:
            if manifest is not None and manifest.activation in _LIVE_SELECTION_ACTIONS:
                message = "Permissions saved. Enable this plugin to load it."
            else:
                message = "Permissions saved. Restart Raman to load this build."
        else:
            message = "Permissions saved." if dialog.is_python else "Match permission saved."
        self._refresh(message)
        if not dialog.is_python:
            self.pluginChanged.emit("match_ranker", entry.id)

    def _queue_python_activation(self, manifest: PackageManifest) -> bool:
        identity = manifest.identity
        if (manifest.activation not in LIVE_PYTHON_ACTIVATIONS
                or self.registry.installed_version(manifest.id) == manifest.version
                or not all(self.permissions.allowed(identity, scope) for scope in manifest.permissions)):
            return False
        self.pending_activations[manifest.id] = identity
        self._refresh("This version will activate when current work finishes.", focus_id=manifest.id)
        activate = lambda: self._activate_release(manifest, identity)
        if self.when_idle is None:
            activate()
        else:
            self.when_idle(activate)
        return True

    def _queue_background_activation(self, manifest: PackageManifest) -> None:
        identity = manifest.identity
        releases = self.background_releases
        permissions = PermissionStore(releases.store.root)
        if not all(permissions.allowed(identity, scope) for scope in manifest.permissions):
            return
        available = {
            (spec.slot, spec.method.contribution_id) for spec in releases.activated_methods()
            if (spec.method.plugin_id, spec.method.version, spec.method.digest)
            == (identity.plugin_id, identity.version, identity.digest)
        }
        if available == set(manifest.contributions):
            return
        self._cancel_background_activation(manifest.id)

        def verify():
            event = current_cancel_event.get()
            return releases.activate_package(identity, cancelled=event.is_set if event is not None else None)

        handle = BackgroundTaskHandle(verify, self)
        self._background_activations[manifest.id] = handle
        self._background_jobs.add(handle)
        handle.drained.connect(lambda: self._background_jobs.discard(handle))
        self.pending_activations[manifest.id] = identity

        def verified(error: str = ""):
            if self._background_activations.get(manifest.id) is not handle:
                return
            self._background_activations.pop(manifest.id)
            self.pending_activations.pop(manifest.id, None)
            if error:
                self.issues[manifest.id] = error
                message = tr("Could not activate {plugin}: {error}").replace("{plugin}", f"{manifest.name} {manifest.version}").replace("{error}", error)
            else:
                self.issues.pop(manifest.id, None)
                self.pluginChanged.emit(_worker_refresh_action(manifest), manifest.id)
                message = tr("{plugin} is active.").replace("{plugin}", f"{manifest.name} {manifest.version}")
            self._refresh(message, focus_id=manifest.id)

        handle.finished.connect(lambda _specs: verified())
        handle.failed.connect(lambda message, _details: verified(message or "The build could not be verified."))
        self._refresh(tr("Checking {plugin}…").replace("{plugin}", f"{manifest.name} {manifest.version}"), focus_id=manifest.id)
        self._background_lane.submit(handle)

    def _cancel_background_activation(self, plugin_id: str) -> None:
        handle = self._background_activations.pop(plugin_id, None)
        if handle is not None:
            self.pending_activations.pop(plugin_id, None)
            self._background_lane.cancel(handle)

    def shutdown_background_activations(self) -> bool:
        for plugin_id in tuple(self._background_activations):
            self._cancel_background_activation(plugin_id)
        return all(not handle.is_running() or handle.wait(2000) for handle in tuple(self._background_jobs))

    def _activate_release(self, manifest: PackageManifest, identity: ReleaseIdentity) -> None:
        if self.pending_activations.get(manifest.id) != identity:
            return
        self.pending_activations.pop(manifest.id)
        def validate(candidate):
            if self.validate_activation is not None:
                self.validate_activation(manifest.activation, manifest.id, candidate)

        try:
            active = activate_installed_plugin(self.store, self.registry, identity, validate=validate)
        except (Exception, SystemExit) as exc:
            self.issues[manifest.id] = str(exc) or type(exc).__name__
            self._refresh(tr("Could not activate {plugin}: {error}").replace("{plugin}", f"{manifest.name} {manifest.version}").replace("{error}", self.issues[manifest.id]))
            return
        if active:
            self.issues.pop(manifest.id, None)
            self.pluginChanged.emit(manifest.activation, manifest.id)
            if manifest.activation == REFRESH_PRESENTATION:
                self.presentationPermissionsChanged.emit()
            if manifest.activation == REFRESH_ANALYSIS_METHODS:
                self.analysisPermissionsChanged.emit()
            self._refresh(tr("{plugin} is active.").replace("{plugin}", f"{manifest.name} {manifest.version}"), focus_id=manifest.id)
        else:
            self._refresh("The selected build changed or is disabled. Choose a version and review its permissions.")

    def _rollback(self) -> None:
        key = "qt" if self._qt_selected() else "ru" if self._language_selected() else None
        if key and center.can_restore(key):
            if QMessageBox.question(self, tr("Plugin center"), retention.desktop_question(key)) == QMessageBox.Yes:
                try:
                    github.restore(key)
                    self._refresh(tr("Restart Raman to apply the plugin change."))
                except (OSError, ValueError) as exc:
                    self.status.setText(str(exc))
            return
        entry = self._selected()
        if entry is None:
            return
        store = self._store_for(entry)
        if store is self.background_releases.store:
            def rollback_background(entry):
                self._cancel_background_activation(entry.id)
                store.rollback(entry.id)
                self.issues.pop(entry.id, None)
                selected = next(item for item in store.installed() if item.id == entry.id)
                if selected.enabled:
                    self._queue_background_activation(read_installed_manifest(selected.path))

            self._update_selection(rollback_background, "Previous version selected; unapproved builds need permission.")
            return
        def rollback_ordinary(selected):
            store.rollback(selected.id)
            self.pending_activations.pop(selected.id, None)
            if self._has_presentation(selected.id, self.manifests.get(selected.id)):
                self.presentationPermissionsChanged.emit()
            if self._has_analysis(selected.id, self.manifests.get(selected.id)):
                self.analysisPermissionsChanged.emit()

        if not self._update_selection(rollback_ordinary, "Previous version selected."):
            return
        selected = self._selected()
        manifest = self.manifests.get(entry.id)
        if manifest is not None and manifest.activation in _LIVE_SELECTION_ACTIONS:
            if selected is not None and selected.id == entry.id and selected.enabled:
                if self.registry.installed_version(manifest.id) == manifest.version:
                    self._refresh("Previous version selected and already loaded.")
                    return
                if self._queue_python_activation(manifest):
                    return
            self._refresh("Previous version selected. Disabled or unapproved builds do not load.")
        else:
            self._refresh("Previous version selected. Python plugins apply this change after restart.")

    def _remove(self) -> None:
        entry = self._selected()
        if entry is None:
            return
        question = (tr("Remove from this profile? Shared files will remain installed.")
                    if self._store_for(entry).shared_root else
                    tr("Remove {id}? Its data and settings will be kept.").replace("{id}", entry.id))
        if entry is not None and QMessageBox.question(
            self, tr("Remove plugin"), question,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes:
            store = self._store_for(entry)
            if store is self.background_releases.store:
                action = _worker_refresh_action(self.manifests.get(entry.id))

                def remove_background(selected):
                    self._cancel_background_activation(selected.id)
                    try:
                        store.uninstall(selected.id)
                    finally:
                        self.issues.pop(selected.id, None)
                        self.pluginChanged.emit(action, selected.id)

                self._update_selection(remove_background, "Worker method removed.")
            else:
                presentation = self._has_presentation(entry.id, self.manifests.get(entry.id))
                analysis = self._has_analysis(entry.id, self.manifests.get(entry.id))

                def remove_ordinary(selected):
                    store.uninstall(selected.id)
                    self.pending_activations.pop(selected.id, None)
                    if presentation:
                        self.presentationPermissionsChanged.emit()
                    if analysis:
                        self.analysisPermissionsChanged.emit()

                self._update_selection(
                    remove_ordinary, "Plugin UI removed. Restart Raman to unload Python code." if presentation else
                    "Analysis methods removed. Restart Raman to unload Python code." if analysis else
                    "Plugin removed from the next session. Restart Raman to apply.",
                )
