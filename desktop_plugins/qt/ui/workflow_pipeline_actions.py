"""Launch installed or local workflow recipes explicitly from saved scientific results."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QInputDialog, QLabel, QPlainTextEdit, QVBoxLayout,
)

from vibrational_finder.ui import language as i18n
from vibrational_finder.core.task_manager import TaskStatus
from vibrational_finder.io.workflow_recipe import read_workflow_recipe
from vibrational_finder.plugin_api.analysis import GAIN_SLOT, MATCH_SLOT
from vibrational_finder.plugin_api.artifacts import ScientificArtifact
from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.plugin_api.processing import TRANSFORM_SLOT
from vibrational_finder.plugin_api.workflow import (
    ArtifactBinding, PipelineDefinition, PipelineMethodInfo, PipelinePort, PipelineRunRequest,
)
from vibrational_finder.plugin_host.pipeline_runtime import PipelineOutcome, PipelineRuntime, PreparedPipeline
from vibrational_finder.plugins import RegisteredContribution
from vibrational_finder.project_document import ProjectDocument
from vibrational_finder.ui.analysis_job_controller import AnalysisJobController


_OVERRIDABLE_SLOTS = frozenset({MATCH_SLOT, GAIN_SLOT, TRANSFORM_SLOT})


@dataclass(frozen=True, slots=True)
class _ProjectIdentity:
    generation: object
    revision: int
    path: Path | None
    saved_revision: int

    @classmethod
    def capture(cls, document: ProjectDocument) -> _ProjectIdentity:
        return cls(document._generation, document.revision, document.path, document.saved_revision)


@dataclass(frozen=True, slots=True)
class _WorkflowRun:
    runtime: PipelineRuntime
    prepared: PreparedPipeline
    identity: _ProjectIdentity


@dataclass(frozen=True, slots=True)
class _WorkflowResult:
    run: _WorkflowRun
    outcome: PipelineOutcome


class _WorkflowJobWork:
    """Keep the saved document identity check on the Qt owner thread."""

    def __init__(self, owner) -> None:
        self.owner = owner

    @staticmethod
    def run(request: _WorkflowRun) -> _WorkflowResult:
        return _WorkflowResult(request, request.runtime.run(request.prepared))

    def apply_if_current(self, result: _WorkflowResult) -> bool:
        request = result.run
        document = self.owner.document
        if document is not request.runtime.document or _ProjectIdentity.capture(document) != request.identity:
            return False
        return request.runtime.apply_if_current(result.outcome)


class _WorkflowInputsDialog(QDialog):
    """Require one explicit choice for every input, even when only one matches."""

    def __init__(
        self, definition: PipelineDefinition, artifacts: tuple[ScientificArtifact, ...], parent, *,
        recipe_path: Path | None = None, methods: tuple[PipelineMethodInfo, ...] = (),
    ) -> None:
        super().__init__(parent)
        self.setObjectName("workflowInputsDialog")
        i18n.caption(self, "Select workflow inputs", "setWindowTitle")
        self.setMinimumWidth(540)
        layout = QVBoxLayout(self)
        self._definition = definition
        self._method_selection: dict[str, QComboBox] = {}
        if recipe_path is not None:
            description = QLabel(
                f"Local recipe: {recipe_path.name}\nWorkflow: {definition.label}\n"
                "Only built-in methods and installed, approved plugin methods can run.",
            )
            description.setTextFormat(Qt.TextFormat.PlainText)
            description.setWordWrap(True)
            layout.addWidget(description)
            steps = QPlainTextEdit()
            steps.setObjectName("workflowRecipeSteps")
            steps.setReadOnly(True)
            steps.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
            steps.setMaximumHeight(110)
            steps.setPlainText("\n".join(
                f"{step.id} · {step.slot} · {step.method.plugin_id}/{step.method.contribution_id} "
                f"· version {step.method.version}"
                for step in definition.steps
            ))
            steps_label = i18n.label("Workflow steps:")
            steps_label.setBuddy(steps)
            layout.addWidget(steps_label)
            layout.addWidget(steps)
        form = QFormLayout()
        layout.addLayout(form)
        for step in definition.steps:
            if recipe_path is None or step.slot not in _OVERRIDABLE_SLOTS:
                continue
            alternatives = tuple(item for item in methods if item.slot == step.slot and item.method != step.method)
            if not alternatives:
                continue
            combo = QComboBox()
            combo.setObjectName(f"workflow-method-{step.id}")
            combo.addItem("Use the recipe's method and settings", None)
            for item in alternatives:
                combo.addItem(f"{item.label} · {item.method.plugin_id} {item.method.version}", item)
                combo.setItemData(combo.count() - 1, item.method.contribution_id, Qt.ItemDataRole.ToolTipRole)
            i18n.caption(combo, "Select another method for this run with its defaults. The recipe is not changed.", "setToolTip")
            label = QLabel(f"Method for {step.id}")
            label.setBuddy(combo)
            form.addRow(label, combo)
            self._method_selection[step.id] = combo
        self._selection: list[tuple[str, QComboBox]] = []
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self._run = buttons.button(QDialogButtonBox.StandardButton.Ok)
        i18n.caption(self._run, "Run workflow")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        for port in definition.inputs:
            combo = QComboBox()
            combo.setObjectName(f"workflow-input-{port.name}")
            combo.addItem("Select a saved result…", None)
            for index, artifact in enumerate(artifacts, 1):
                if artifact.ref.kind != port.artifact_kind:
                    continue
                role = f" [{artifact.output_name}]" if artifact.output_name is not None else ""
                combo.addItem(f"{index}. {artifact.title}{role} · {artifact.method.plugin_id}", artifact.ref)
                combo.setItemData(combo.count() - 1, artifact.ref.id, Qt.ItemDataRole.ToolTipRole)
            label = QLabel(f"{port.name} ({port.artifact_kind})")
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setBuddy(combo)
            form.addRow(label, combo)
            self._selection.append((port.name, combo))
            combo.currentIndexChanged.connect(self._selection_changed)
        layout.addWidget(buttons)
        self._selection_changed()

    def _selection_changed(self, *_args) -> None:
        self._run.setEnabled(all(isinstance(combo.currentData(), ArtifactRef) for _, combo in self._selection))

    def bindings(self) -> tuple[ArtifactBinding, ...]:
        bindings = []
        for name, combo in self._selection:
            ref = combo.currentData()
            if not isinstance(ref, ArtifactRef):
                raise ValueError(f"Choose a saved result for {name}.")
            bindings.append(ArtifactBinding(name, ref))
        return tuple(bindings)

    def definition_for_run(self) -> PipelineDefinition:
        if not self._method_selection:
            return self._definition
        steps = []
        for step in self._definition.steps:
            combo = self._method_selection.get(step.id)
            override = combo.currentData() if combo is not None else None
            if isinstance(override, PipelineMethodInfo):
                parameters = dict(override.default_parameters)
                # The limit and background state describe the inputs/run, not the scorer.
                for key in ("result_limit", "background_corrected"):
                    if key in parameters and key in step.parameters:
                        parameters[key] = step.parameters[key]
                step = replace(step, method=override.method, parameters=parameters)
            steps.append(step)
        return replace(self._definition, steps=tuple(steps))


class WorkflowPipelineFlow(QObject):
    def __init__(self, owner, dialog, refresh) -> None:
        super().__init__(dialog)
        self.owner = owner
        self.dialog = dialog
        self.refresh = refresh
        self.runtime = PipelineRuntime(owner.document, owner._ensure_background_releases())
        self._generation = owner.document._generation
        if getattr(owner, "_workflow_pipeline_job", None) is None:
            owner._workflow_pipeline_job = AnalysisJobController(
                _WorkflowJobWork(owner), owner, lane=owner._background_lane, task_label="Scientific workflow",
            )
        self.job: AnalysisJobController = owner._workflow_pipeline_job
        self._progress_timer = QTimer(self)
        self._progress_timer.setInterval(125)
        self._progress_timer.timeout.connect(self._show_task_progress)
        self._last_status: str | None = None
        dialog.set_workflow_available(bool(self._choices()))
        self._running_changed(self.job.is_running())
        dialog.workflowRequested.connect(self.start)
        dialog.workflowRecipeRequested.connect(self.start_recipe)
        dialog.cancelWorkflowRequested.connect(self.job.cancel)
        self.job.runningChanged.connect(self._running_changed)
        self.job.succeeded.connect(self._saved)
        self.job.failed.connect(self._failed)
        self.job.stale.connect(self._stale)
        self.job.cancelled.connect(self._cancelled)

    def _choices(self) -> dict[str, RegisteredContribution]:
        return {
            f"{entry.contribution.label} · {entry.plugin_id} / {entry.contribution.id} {entry.plugin_version}": entry
            for entry in self.runtime.available() if entry.release is not None
        }

    def _running_changed(self, running: bool) -> None:
        self.dialog.set_workflow_running(running)
        self._last_status = None
        if running:
            self._progress_timer.start()
        else:
            self._progress_timer.stop()

    def _show_task_progress(self) -> None:
        snapshot = self.job.task_snapshot()
        if snapshot is None:
            return
        if snapshot.status is TaskStatus.QUEUED:
            message = "Workflow queued; waiting for the background worker…"
        elif snapshot.status is TaskStatus.RUNNING:
            progress = snapshot.progress
            label = progress.message or "Running workflow…"
            percent = f" · {100 * progress.completed // progress.total}%" if progress.total else ""
            message = f"{label}{percent}"
        else:
            return
        if message != self._last_status:
            self._last_status = message
            self.dialog.set_status(message)

    def _current(self, identity: _ProjectIdentity | None = None) -> bool:
        document = self.owner.document
        return (
            document is self.runtime.document and document._generation is self._generation
            and (identity is None or _ProjectIdentity.capture(document) == identity)
        )

    def _start_identity(self) -> _ProjectIdentity | None:
        if self.job.is_running():
            return None
        if not self._current():
            self.dialog.set_status("The project changed. Close and reopen Scientific results.")
            return None
        return _ProjectIdentity.capture(self.owner.document)

    def start(self) -> None:
        identity = self._start_identity()
        if identity is None:
            return
        choices = self._choices()
        if not choices:
            self.dialog.set_workflow_available(False)
            self.dialog.set_status("No installed workflow is currently available.")
            return
        selected, ok = QInputDialog.getItem(
            self.dialog, i18n.tr("Run workflow"), i18n.tr("Installed workflow:"), list(choices), 0, False,
        )
        if not ok or selected not in choices:
            return
        if not self._current(identity):
            self.dialog.set_status("The project changed while selecting the workflow. Try again.")
            return
        provider = choices[selected]
        self._select_inputs_and_run(provider.contribution.implementation, identity, provider=provider)

    def start_recipe(self) -> None:
        identity = self._start_identity()
        if identity is None:
            return
        filename, _filter = QFileDialog.getOpenFileName(
            self.dialog, i18n.tr("Open workflow recipe"), "", "Raman workflow recipes (*.json *.JSON)",
        )
        if not filename:
            return
        if not self._current(identity):
            self.dialog.set_status("The project changed while opening the workflow recipe. Try again.")
            return
        path = Path(filename)
        try:
            definition = read_workflow_recipe(path)
        except (OSError, ValueError, RecursionError) as exc:
            self.dialog.set_status(f"Could not open workflow recipe: {exc}")
            return
        self._select_inputs_and_run(definition, identity, provider=None, recipe_path=path)

    def _select_inputs_and_run(
        self, definition: PipelineDefinition, identity: _ProjectIdentity, *,
        provider: RegisteredContribution | None, recipe_path: Path | None = None,
    ) -> None:
        artifacts = self.owner.document.state.artifacts
        try:
            ports = definition.inputs
            if len(ports) > 8 or not all(isinstance(port, PipelinePort) for port in ports):
                raise ValueError("This workflow has an invalid input declaration.")
            kinds = {artifact.ref.kind for artifact in artifacts}
            missing = [f"{port.name} ({port.artifact_kind})" for port in ports if port.artifact_kind not in kinds]
            if missing:
                self.dialog.set_status("Save a result for each missing workflow input: " + ", ".join(missing))
                return
            methods = (self.runtime.available_methods() if recipe_path is not None
                       and any(step.slot in _OVERRIDABLE_SLOTS for step in definition.steps) else ())
            picker = _WorkflowInputsDialog(definition, artifacts, self.dialog, recipe_path=recipe_path,
                                           methods=methods)
            try:
                if picker.exec() != QDialog.DialogCode.Accepted:
                    return
                bindings = picker.bindings()
                definition = picker.definition_for_run()
            finally:
                picker.deleteLater()
            if not self._current(identity):
                self.dialog.set_status("The project changed while selecting workflow inputs. Try again.")
                return
            if self.job.is_running():
                return
            prepared = self.runtime.prepare(PipelineRunRequest(definition, bindings), provider=provider)
        except (OSError, ValueError, RecursionError, TypeError, AttributeError) as exc:
            self.dialog.set_status(f"Workflow could not start: {exc}")
            return
        self.dialog.set_workflow_outputs(())
        self.dialog.set_status("Workflow queued; waiting for the background worker…")
        self.job.start(_WorkflowRun(self.runtime, prepared, identity))
        self._show_task_progress()

    def _saved(self, result: _WorkflowResult) -> None:
        self.refresh()
        outcome = result.outcome
        self.dialog.set_workflow_outputs(outcome.result.outputs)
        count = len(outcome.artifacts)
        message = ("Workflow complete. One result added. Save the project to keep it."
                   if count == 1 else f"Workflow complete. {count} results added. Save the project to keep them.")
        if outcome.result.warnings:
            message += "\n" + "\n".join(outcome.result.warnings)
        self.dialog.set_status(message)

    def _failed(self, message: str, _details: str) -> None:
        self.dialog.set_status(f"Workflow failed: {message}")

    def _stale(self, _result: _WorkflowResult) -> None:
        self.dialog.set_status("Workflow results were not added: the project or a plugin changed during the run.")

    def _cancelled(self) -> None:
        self.dialog.set_status("Workflow cancelled.")

    def close(self) -> None:
        self.job.cancel()
