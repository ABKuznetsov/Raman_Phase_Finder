"""Scientific results actions and display projections shared by desktop renderers."""

from dataclasses import dataclass

from vibrational_finder.plugin_api.artifacts import (
    AcceptedPhasesResult, BandsResult, ReferenceSetResult, ScalarResult, SpectrumResult, TableResult,
)
from vibrational_finder.plugin_api.background import Scalar, SpectrumView
from vibrational_finder.plugin_api.frontend import (
    CANCEL_ANALYSIS, CANCEL_WORKFLOW, CAPTURE_BANDS, CAPTURE_PHASES, CAPTURE_REFERENCES, CAPTURE_SPECTRUM,
    LIST_ANALYSES, LIST_WORKFLOWS, OPEN_WORKFLOW, RUN_ANALYSIS, RUN_WORKFLOW, SUMMARIZE_SPECTRUM, AnalysisChoice,
)
from vibrational_finder.plugin_api.ui import ActionAvailability, ActionDescriptor
from vibrational_finder.plugin_api.workflow import PipelinePort
from vibrational_finder.scientific_results_controller import ScientificResultsController

CAPTURE_OPERATIONS = {
    CAPTURE_SPECTRUM: ScientificResultsController.capture_spectrum,
    CAPTURE_BANDS: ScientificResultsController.capture_bands,
    CAPTURE_REFERENCES: ScientificResultsController.capture_references,
    CAPTURE_PHASES: ScientificResultsController.capture_accepted_phases,
}
RESULT_ACTIONS = {
    action: ActionDescriptor(action, label, ActionAvailability(requires_project=True))
    for action, label in (
        (CAPTURE_SPECTRUM, "Capture spectrum"),
        (CAPTURE_BANDS, "Capture measured bands"),
        (CAPTURE_REFERENCES, "Capture reference lines"),
        (CAPTURE_PHASES, "Capture accepted phases"),
        (SUMMARIZE_SPECTRUM, "Summarize selected spectrum"),
        (LIST_ANALYSES, "Run plugin method…"),
        (RUN_ANALYSIS, "Run plugin method"),
        (CANCEL_ANALYSIS, "Cancel calculation"),
        (OPEN_WORKFLOW, "Open workflow recipe…"),
        (LIST_WORKFLOWS, "Run workflow…"),
        (RUN_WORKFLOW, "Run workflow"),
        (CANCEL_WORKFLOW, "Cancel workflow"),
    )
}
RESULT_PAGE_SIZE = 250
_MAX_DISPLAY_INPUTS = 3


def available_capture(controller, spectrum_id):
    return tuple(action for action, allowed in (
        (CAPTURE_SPECTRUM, spectrum_id is not None),
        (CAPTURE_BANDS, spectrum_id in controller.document.state.sample_bands),
        (CAPTURE_REFERENCES, controller.can_capture_references(spectrum_id)),
        (CAPTURE_PHASES, spectrum_id is not None and controller.can_capture_accepted_phases(spectrum_id)),
    ) if allowed)


def result_label(artifact):
    role = f" · {artifact.output_name}" if artifact.output_name is not None else ""
    return f"{artifact.title}{role} · {artifact.ref.kind}"


def analysis_choice(spec):
    method = spec.method
    label = f"{spec.label} · {method.plugin_id} / {method.contribution_id} {method.version}"
    ports = (tuple(PipelinePort(p.name, p.kind) for p in spec.input_ports) if spec.input_ports
             else (PipelinePort("input", spec.input_kind),))
    return AnalysisChoice(method, label, ports, spec.parameters, bool(spec.input_ports))


def result_provenance(artifact, artifacts):
    method = artifact.method
    inputs = ", ".join(f"{ref.kind}: {ref.id}" for ref in artifact.inputs[:_MAX_DISPLAY_INPUTS])
    remaining_inputs = len(artifact.inputs) - _MAX_DISPLAY_INPUTS
    if remaining_inputs > 0:
        inputs += f" and {remaining_inputs:,} more"
    details = [
        f"Producer: {method.plugin_id} / {method.contribution_id} · version {method.version}",
        f"Release SHA-256: {method.digest or 'not recorded'}",
    ]
    if artifact.run_id is not None:
        details.append(f"Calculation: {artifact.run_id}")
        details.append(f"Output: {artifact.output_name}")
    if artifact.input_bindings:
        details.append("Named inputs:")
        for name, ref in artifact.input_bindings.items():
            linked = artifacts.get(ref)
            description = f"{linked.title} · " if linked is not None else ""
            details.append(f"  {name}: {description}{ref.kind}: {ref.id}")
    else:
        details.append(f"Inputs: {inputs or 'none'}")
    if artifact.source_spectrum_id is not None:
        details.append(f"Source spectrum: {artifact.source_spectrum_id}")
    if artifact.input_digest is not None:
        details.append(f"Input SHA-256: {artifact.input_digest}")
    if artifact.effective_parameters:
        values = ", ".join(f"{key}={value}" for key, value in artifact.effective_parameters.items())
        details.append(f"Effective parameters: {values}")
    if (diagnostics := artifact.diagnostics) is not None:
        if diagnostics.backend:
            details.append(f"Backend: {diagnostics.backend}" + (
                f" ({diagnostics.backend_version})" if diagnostics.backend_version else ""
            ))
        elif diagnostics.backend_version:
            details.append(f"Backend version: {diagnostics.backend_version}")
        details.extend(f"Warning: {warning}" for warning in diagnostics.warnings)
    return "\n".join(details)


@dataclass(frozen=True, slots=True)
class ResultContent:
    scalar: str | None = None
    spectrum: SpectrumView | None = None
    columns: tuple[str, ...] = ()
    rows: tuple[tuple[Scalar | None, ...], ...] = ()


@dataclass(frozen=True, slots=True)
class ResultPage:
    offset: int
    cells: tuple[tuple[str, ...], ...]
    caption: str
    previous: bool
    following: bool


def result_page(rows, offset=0, direction=0):
    """Format only visible cells. Raw results retain types and numerical precision."""
    total = len(rows)
    last = max(0, total - 1) // RESULT_PAGE_SIZE
    start = min(last, max(0, offset // RESULT_PAGE_SIZE + direction)) * RESULT_PAGE_SIZE
    end = min(start + RESULT_PAGE_SIZE, total)
    cells = tuple(tuple("—" if value is None else str(value) for value in row)
                  for row in rows[start:end])
    return ResultPage(start, cells, f"{start + 1 if total else 0}–{end} / {total}", start > 0, end < total)


def _column(label, unit):
    return f"{label} [{unit}]" if unit else label


def _reference_content(references, accepted):
    headers = ("Reference", "Formula", "Unshifted position [cm⁻¹]")
    if accepted:
        headers += ("Saved shift [cm⁻¹]",)
    headers += ("Intensity [unit unknown]", "Width [cm⁻¹]", "Mode", "Assignment",
                "Uncertainty [cm⁻¹]", "Prominence [unit unknown]", "Confidence", "Reference key")
    rows = tuple(
        (reference.name or "—", reference.formula or "—", band.position)
        + ((shift,) if accepted else ())
        + (band.intensity, band.width, band.mode, band.vibration, band.uncertainty,
           band.prominence, band.confidence, f"{reference.key.source_id}: {reference.key.entry_id}")
        for reference, shift in references
        for band in reference.bands
    )
    return ResultContent(columns=headers, rows=rows)


def result_content(payload):
    if isinstance(payload, ScalarResult):
        value = str(payload.value)
        if payload.uncertainty is not None:
            value += f" ± {payload.uncertainty}"
        if payload.unit:
            value += f" {payload.unit}"
        return ResultContent(scalar=value)
    if isinstance(payload, SpectrumResult):
        return ResultContent(spectrum=payload.spectrum)
    if isinstance(payload, BandsResult):
        return ResultContent(
            columns=(_column("Position", payload.x_unit), _column("Intensity", payload.y_unit),
                     _column("Width", payload.x_unit), "Mode", "Assignment", _column("Uncertainty", payload.x_unit),
                     "Prominence", "Confidence"),
            rows=tuple((band.position, band.intensity, band.width, band.mode, band.vibration, band.uncertainty,
                        band.prominence, band.confidence) for band in payload.bands),
        )
    if isinstance(payload, ReferenceSetResult):
        return _reference_content(((ref, None) for ref in payload.references), False)
    if isinstance(payload, AcceptedPhasesResult):
        return _reference_content(((phase.reference, phase.shift) for phase in payload.phases), True)
    if isinstance(payload, TableResult):
        return ResultContent(columns=tuple(_column(col.label, col.unit) for col in payload.columns), rows=payload.rows)
    raise ValueError("Unsupported scientific result.")


def spectrum_result_groups(artifacts):
    """Group standard linked artifacts without importing the originating plugin."""
    from vibrational_finder.plugin_api.project_storage import result_group
    groups = {}
    for result in artifacts:
        key = result_group(result)
        if key is None:
            continue
        groups.setdefault(key, []).append((result.title,result.ref))
    return tuple((source,title,tuple(rows)) for (source,_,_,title),rows in groups.items())
