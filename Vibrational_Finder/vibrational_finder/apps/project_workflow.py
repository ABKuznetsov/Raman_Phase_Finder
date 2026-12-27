"""Headless project operations using the same document, map and workflow controllers as the desktop."""

from pathlib import Path

from vibrational_finder.apps.map_workspace import extract_map
from vibrational_finder.io.project_io import PROJECT_SUFFIXES, load_project
from vibrational_finder.project_document import ProjectDocument
from vibrational_finder.scientific_results_controller import ScientificResultsController


def _workflow(document, workflow, ref):
    from vibrational_finder.apps.frontend_workflows import open_recipe
    from vibrational_finder.plugin_host.background_releases import BackgroundReleases
    from vibrational_finder.plugin_host.pipeline_runtime import PipelineRuntime

    runtime = PipelineRuntime(document, BackgroundReleases())
    recipe = open_recipe(workflow, runtime)
    outcome = runtime.run(recipe.prepare(runtime, (ref,)))
    if not runtime.apply_if_current(outcome):
        raise ValueError("The project or a method changed while executing the workflow.")
    return {item.name: item.artifact for item in outcome.result.outputs}


def run_project(project: Path, output: Path, *, map_number=None, pixels=None, workflow=None) -> dict:
    """Run an explicit recipe or intensity summary and save a new, self-contained project."""
    if pixels is not None and map_number is None:
        raise ValueError("Pixel coordinates require a map.")
    if output.suffix.lower() not in PROJECT_SUFFIXES or output.exists():
        raise ValueError("Choose an unused .rpff or .scp output path.")
    document = ProjectDocument(load_project(project, lazy=True), path=project)
    try:
        if map_number is not None:
            extract_map(document, map_number, pixels)
        active = document.active_spectrum()
        if active is None:
            raise ValueError("Select a measurement or specify a Raman map.")
        results = ScientificResultsController(document)
        source = results.capture_spectrum(active.id)
        if workflow is None:
            maximum, extrema = results.summarize_spectrum(source)
            outputs = {"maximum": maximum, "extrema": extrema}
        else:
            outputs = _workflow(document, workflow, source)
        request = document.prepare_save(output, overwrite=False)
        path = request.write()
        report = {"project": str(path), "spectrum": active.id,
                  "outputs": {name: {"id": ref.id, "kind": ref.kind} for name, ref in outputs.items()}}
        if workflow is None:
            report["maximum"] = results.resolve(maximum).payload.value
        return report
    finally:
        document.close_workbench()


def verify_summary(project, output_id):
    """Read-only check of a saved intensity summary, independent of active selection."""
    from vibrational_finder.io.project_sqlite import read_result_run
    from vibrational_finder.services.core_intensity_summary import INTENSITY_SUMMARY, intensity_extrema

    items = read_result_run(project, output_id)
    selected = next(item for item in items if item.ref.id == output_id)
    outputs = {item.output_name: item for item in items if item.run_id == selected.run_id}
    if (selected.method != INTENSITY_SUMMARY or set(outputs) != {"maximum", "extrema"}
            or len(selected.inputs) != 1 or selected.inputs[0].kind != "spectrum"
            or selected.input_bindings.get("spectrum") != selected.inputs[0]):
        raise ValueError("Select a complete native intensity summary.")
    source = next(item for item in items if item.ref == selected.inputs[0])
    if intensity_extrema(source.payload.spectrum) != (outputs["maximum"].payload, outputs["extrema"].payload):
        raise ValueError("Saved intensity summary disagrees with its spectrum.")
    return {"verified": True, "run": selected.run_id, "source": source.ref.id}
