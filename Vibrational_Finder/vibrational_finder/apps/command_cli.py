"""Execute local project commands through the same revision checks as the Tk frontend."""
import argparse
import json
from pathlib import Path
from time import sleep

from vibrational_finder.apps.frontend_session import FrontendSession
from vibrational_finder.apps.frontend_workspace import WORKSPACE_ACTIONS
from vibrational_finder.interface_model.commands import Command
from vibrational_finder.io.project_io import PROJECT_SUFFIXES
from vibrational_finder.plugin_api import frontend as api
from vibrational_finder.plugin_api.common import ArtifactRef


# Never run desktop dialogs, update checks, provider configuration or arbitrary plugin
# routes from a batch. File writes are reserved for the explicit output argument.
LOCAL_ACTIONS = frozenset({
    *WORKSPACE_ACTIONS, Command.UNDO_PROJECT, Command.REDO_PROJECT, api.IMPORT_SPECTRUM,
    api.SELECT_SPECTRUM, api.UNDO_IMPORT, api.EDIT_MEASUREMENT, api.CAPTURE_SPECTRUM,
    api.CAPTURE_BANDS, api.CAPTURE_REFERENCES, api.CAPTURE_PHASES, api.SUMMARIZE_SPECTRUM,
    api.PREVIEW_PROCESSING, api.APPLY_PROCESSING, api.CANCEL_PROCESSING,
    api.BACKGROUND_PREVIEW, api.BACKGROUND_APPLY, api.BACKGROUND_UNDO,
    Command.UNDO_PROCESSING, Command.REDO_PROCESSING, Command.RESET_PROCESSING,
    Command.CALIBRATE_AXIS, api.SET_PHASE_DISPLAY, api.CLEAR_RESULTS, api.SET_RESULT_VISIBLE,
    api.RESULT_COLOR, api.REMOVE_PHASE, api.SET_PHASE_SEARCH_OPTIONS, api.MOVE_PLOT_LEGEND,
    api.SELECT_BAND, api.ADD_PLOT_BAND, api.MOVE_PLOT_BAND, api.DELETE_PLOT_BAND,
})


def _target(row, view):
    if row == "active" and view.active_spectrum:
        return view.active_spectrum
    if row == "preview" and view.processing_preview:
        return view.processing_preview.target
    if row == "preview" and view.background_preview:
        return view.background_preview
    if row == "selected-result" and view.result_selection:
        return view.result_selection
    if row == "last-result" and view.scientific_results:
        return view.scientific_results[-1].ref
    if row == "band-plot" and view.band_plot.add_target:
        return view.band_plot.add_target
    if row == "selected-band" and view.selected_band:
        return view.selected_band
    if row == "project" and view.project_tree:
        return view.project_tree[0].target
    if (type(row) is not dict or row.keys() != {"kind", "id"}
            or not all(type(v) is str and v for v in row.values())):
        raise ValueError("Choose an existing target with kind and id.")
    return ArtifactRef(**row)


def request(step, view):
    if type(step) is not dict or step.keys() - {"action_id", "parameters", "targets", "selected_paths"}:
        raise ValueError("Invalid command fields.")
    key = step.get("action_id")
    if not isinstance(key, str) or key not in LOCAL_ACTIONS or not any(a.id == key for a in view.actions):
        raise ValueError(f"Unavailable command: {key}")
    params, paths, targets = step.get("parameters", {}), step.get("selected_paths", []), step.get("targets", [])
    if type(params) is not dict or type(paths) is not list or type(targets) is not list:
        raise ValueError("Invalid parameters, paths or targets.")
    if paths and (key != api.IMPORT_SPECTRUM or not all(type(p) is str and p.strip() for p in paths)):
        raise ValueError("Only spectrum imports accept input paths.")
    return api.FrontendCommand(key, view.revision, parameters=params, selected_paths=tuple(paths),
                               targets=tuple(_target(t, view) for t in targets))


def submit(host, command):
    receipt = host.submit(command)
    if receipt.status != "accepted":
        raise ValueError(receipt.message or receipt.status)
    view = host.read_view()
    while receipt.job is not None:
        job = next((j for j in view.jobs if j.target == receipt.job), None)
        if job is None:
            raise ValueError("Missing completion receipt.")
        if job.status == "finished":
            break
        if job.status not in ("queued", "running"):
            raise ValueError(job.message or job.status)
        sleep(.02)
        view = host.read_view()
    return view


def run(project, steps, output=None, *, find=None):
    if project.suffix.lower() not in PROJECT_SUFFIXES or not project.is_file():
        raise ValueError("Choose an existing Raman project.")
    if output and (output.exists() or output.suffix.lower() not in PROJECT_SUFFIXES):
        raise ValueError("Choose an unused RPFF or SCP output path.")
    if steps and not output:
        raise ValueError("Choose --output for the edited project.")
    with FrontendSession([str(project)], None) as host:
        view = host.read_view()
        # Wait for the initial plugin catalogue before taking a revision for step one.
        while view.jobs and view.jobs[-1].status in {"queued", "running"}:
            sleep(.02)
            view = host.read_view()
        for i, step in enumerate(steps, 1):
            try:
                view = submit(host, request(step, view))
            except (TypeError, ValueError, OSError) as exc:
                raise ValueError(f"Step {i}: {exc}") from exc
        if output:
            view = submit(host, api.FrontendCommand(api.SAVE_PROJECT, view.revision, selected_paths=(str(output),)))
        from vibrational_finder.interface_model.project_tree_edit import frontend_tree
        tree = frontend_tree(view)
        checked = view.workspace.checked if view.workspace else frozenset()
        nodes = view.project_tree
        if find is not None:
            from vibrational_finder.interface_model.project_tree_edit import matching_rows
            nodes = matching_rows(((node, node.name) for node in nodes if node.target.kind in ("series", "spectrum")), find)
        return dict(project=str(output or project), completed=len(steps),
                    series=[dict(id=group, members=list(members), checked=tree.counts(group, checked)[0])
                            for group, members in tree.members.items()],
                    actions=sorted({a.id for a in view.actions if a.id in LOCAL_ACTIONS}),
                    processing=[p.key for p in view.processing_panels if p.preview_available],
                    tree=[dict(kind=t.target.kind, id=t.target.id, name=t.name, **({"note": t.note} if t.note else {})) for t in nodes],
                    results=[dict(kind=a.ref.kind, id=a.ref.id) for a in view.scientific_results])


def main(argv):
    parser = argparse.ArgumentParser(prog="raman-finder commands", description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--step", type=json.loads, action="append", default=[], help="JSON command, repeatable")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--find", help="Filter series and spectra by name")
    args = parser.parse_args(argv)
    try:
        print(json.dumps(run(args.project, args.step, args.output, find=args.find), ensure_ascii=False, allow_nan=False))
    except (OSError, ValueError, TypeError) as exc:
        parser.error(str(exc))
    return 0
