"""Run approved analysis on the saved result selected in the Qt viewer."""

from __future__ import annotations

from PySide6.QtCore import QObject, Qt
from PySide6.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QFormLayout, QInputDialog, QLabel, QVBoxLayout

from vibrational_finder.ui import language as i18n
from vibrational_finder.plugin_api.artifacts import ScientificArtifact
from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.plugin_api.custom_analysis import CustomInputPort
from vibrational_finder.plugin_host.custom_analysis_work import CustomAnalysisWork
from vibrational_finder.ui.analysis_job_controller import AnalysisJobController
from vibrational_finder.ui.numerical_method_fields import NumericalMethodFields


def _choose_parameters(parent, spec):
    if not spec.parameters:
        return {}
    form = QDialog(parent)
    i18n.caption(form, "Analysis parameters", "setWindowTitle")
    layout = QVBoxLayout(form)
    fields = NumericalMethodFields()
    layout.addWidget(fields)
    fields.select(spec)
    status = QLabel()
    status.setTextFormat(Qt.TextFormat.PlainText)
    status.setWordWrap(True)
    layout.addWidget(status)
    controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    layout.addWidget(controls)
    values = {}

    def accept():
        try:
            values.update(fields.parameters(spec.method))
        except ValueError as exc:
            status.setText(str(exc))
        else:
            form.accept()

    controls.accepted.connect(accept)
    controls.rejected.connect(form.reject)
    try:
        return values if form.exec() == QDialog.DialogCode.Accepted else None
    finally:
        form.deleteLater()


class CustomNamedInputsDialog(QDialog):
    """Choose one same-project saved result explicitly for each typed role."""

    def __init__(
        self, ports: tuple[CustomInputPort, ...], artifacts: tuple[ScientificArtifact, ...],
        anchor: ArtifactRef, parent=None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("customNamedInputsDialog")
        i18n.caption(self, "Select saved inputs", "setWindowTitle")
        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)
        self._selection: dict[str, QComboBox] = {}
        self._controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self._controls.accepted.connect(self.accept)
        self._controls.rejected.connect(self.reject)
        unambiguous_anchor = sum(port.kind == anchor.kind for port in ports) == 1
        for port in ports:
            combo = QComboBox()
            combo.setObjectName(f"custom-input-{port.name}")
            combo.addItem("Select a saved result…", None)
            for index, artifact in enumerate(artifacts, 1):
                if artifact.ref.kind == port.kind:
                    output = f" [{artifact.output_name}]" if artifact.output_name is not None else ""
                    combo.addItem(f"{index}. {artifact.title}{output} · {artifact.method.plugin_id}", artifact.ref)
                    combo.setItemData(combo.count() - 1, artifact.ref.id, Qt.ItemDataRole.ToolTipRole)
                    if unambiguous_anchor and artifact.ref == anchor:
                        combo.setCurrentIndex(combo.count() - 1)
            label_text = f"{port.label} ({port.kind})"
            if sum((other.label.casefold(), other.kind) == (port.label.casefold(), port.kind) for other in ports) > 1:
                label_text += f" · {port.name}"
            label = QLabel(label_text)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setBuddy(combo)
            form.addRow(label, combo)
            self._selection[port.name] = combo
            combo.currentIndexChanged.connect(self._selection_changed)
        layout.addWidget(self._controls)
        self._selection_changed()

    def _selection_changed(self, *_args) -> None:
        self._controls.button(QDialogButtonBox.StandardButton.Ok).setEnabled(
            all(isinstance(widget.currentData(), ArtifactRef) for widget in self._selection.values()),
        )

    def bindings(self) -> dict[str, ArtifactRef]:
        bindings = {}
        for name, widget in self._selection.items():
            ref = widget.currentData()
            if not isinstance(ref, ArtifactRef):
                raise ValueError(f"Choose a saved result for {name}.")
            bindings[name] = ref
        return bindings


class CustomAnalysisFlow(QObject):
    def __init__(self, owner, dialog, refresh) -> None:
        super().__init__(dialog)
        self.owner = owner
        self.dialog = dialog
        self.refresh = refresh
        self._generation = owner.document._generation
        if getattr(owner, "_custom_analysis_job", None) is None:
            work = CustomAnalysisWork(owner.document, owner._ensure_background_releases())
            owner._custom_analysis_job = AnalysisJobController(work, owner, lane=owner._background_lane)
        self.job = owner._custom_analysis_job
        self.work = self.job.analysis_controller
        dialog.customAnalysisRequested.connect(self.start)
        dialog.cancelCustomAnalysisRequested.connect(self.job.cancel)
        self.job.runningChanged.connect(dialog.set_custom_analysis_running)
        self.job.succeeded.connect(self._saved)
        self.job.failed.connect(self._failed)
        self.job.stale.connect(self._stale)
        self.job.cancelled.connect(self._cancelled)

    def start(self, ref: ArtifactRef) -> None:
        from vibrational_finder.interface_model.scientific_results import analysis_choice

        if self.job.is_running():
            return
        if self.owner.document._generation is not self._generation:
            self.dialog.set_status("The project changed. Close and reopen Scientific results.")
            return
        choices = {
            analysis_choice(spec).label: spec
            for spec in self.work.methods_for(ref.kind)
        }
        if not choices:
            self.dialog.set_status(f"No approved analysis method accepts a {ref.kind} result. See Plugins → Manage plugins.")
            return
        name, ok = QInputDialog.getItem(
            self.dialog, "Run plugin method", "Method for the saved result:", list(choices), 0, False,
        )
        if not ok or name not in choices:
            return
        if self.owner.document._generation is not self._generation:
            self.dialog.set_status("The project changed. Close and reopen Scientific results.")
            return
        spec = choices[name]
        try:
            selected = ref
            if spec.input_ports:
                available = self.owner.document.state.artifacts
                kinds = {artifact.ref.kind for artifact in available}
                missing = [port.label for port in spec.input_ports if port.kind not in kinds]
                if missing:
                    self.dialog.set_status("Save a result for each missing input first: " + ", ".join(missing))
                    return
                picker = CustomNamedInputsDialog(spec.input_ports, available, ref, self.dialog)
                try:
                    if picker.exec() != QDialog.DialogCode.Accepted:
                        return
                    selected = picker.bindings()
                finally:
                    picker.deleteLater()
            parameters = _choose_parameters(self.dialog, spec)
            if parameters is None:
                return
            if self.owner.document._generation is not self._generation:
                self.dialog.set_status("The project changed. Close and reopen Scientific results.")
                return
            request = self.work.make_request(spec.method, selected, parameters)
        except (OSError, ValueError, RecursionError) as exc:
            self.dialog.set_status(str(exc))
            return
        self.dialog.set_status("Running the approved method on the saved result…")
        self.job.start(request)

    def _saved(self, outcome) -> None:
        self.refresh()
        self.dialog.select_ref(outcome.artifact.ref)
        count = len(outcome.artifacts)
        if count == 1:
            self.dialog.set_status("Result added. Save the project to keep it.")
        else:
            self.dialog.set_status(f"{count} results added. Save the project to keep them.")

    def _failed(self, message: str, _details: str) -> None:
        self.dialog.set_status(f"Analysis failed: {message}")

    def _stale(self, _outcome) -> None:
        self.dialog.set_status("Result was not added: the project or plugin changed during analysis.")

    def _cancelled(self) -> None:
        self.dialog.set_status("Analysis cancelled.")

    def close(self) -> None:
        self.job.cancel()
