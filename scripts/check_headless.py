"""Exercise the staged application with all desktop toolkits unavailable."""

from __future__ import annotations

from contextlib import redirect_stdout
from importlib.util import find_spec
import io
import json
import os
from pathlib import Path
import sys
import tempfile


class NoGUI:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".", 1)[0] in {
            "tkinter", "_tkinter", "PySide2", "PySide6", "PyQt5", "PyQt6", "qtpy", "pyqtgraph", "wx", "kivy",
            "matplotlib", "OpenGL", "PyQtGraph", "PySide", "PyQt4", "PyQt", "PySide6_Essentials",
            "shiboken6", "PyQt6_sip", "PIL", "vtk",
        }:
            raise ModuleNotFoundError(f"Headless release check blocked {fullname}", name=fullname)


def check(root: Path, storage: Path):
    sys.meta_path.insert(0, NoGUI())
    sys.path[:0] = [str(root / "Vibrational_Finder"), str(root / "toolkit")]
    for name in ("IR_RAMAN_SCI_ROOT", "IR_RAMAN_DATA_DIR", "IR_RAMAN_LOG_DIR", "IR_RAMAN_PHASE_FINDER_CACHE_DIR",
                 "SCIENTIFIC_CORE_UARM_DIR", "MPLCONFIGDIR", "NUMBA_CACHE_DIR"):
        os.environ[name] = str(storage / name)
    for name in ("RAMAN_BUNDLED_CORE", "RAMAN_CORE_PIN"):
        os.environ.pop(name, None)
    os.environ.update(RAMAN_HOST_ROOT=str(root), IR_RAMAN_OFFLINE="1")

    from vibrational_finder.apps.frontend_session import FrontendSession
    from vibrational_finder.apps.raman_cli import project_main
    from vibrational_finder.io.project_io import load_project, save_project
    from vibrational_finder.models import ObservedSpectrum, SignalKind
    from vibrational_finder.project_document import ProjectDocument
    from vibrational_finder.project_state import VibrationalProjectState

    doc = ProjectDocument(VibrationalProjectState())
    doc.import_observed(ObservedSpectrum(id="test", name="Spectrum", kind=SignalKind.RAMAN,
                                         x=[100., 200., 300.], y=[-1., 8.5, 2.]))
    path = save_project(doc.state, storage / "input.rpff", overwrite=False)
    with FrontendSession([str(path)], None) as host:
        view = host.read_patch().apply(None)
        if view.context.spectrum.y != (-1., 8.5, 2.):
            raise RuntimeError("Headless frontend lost the selected spectrum.")
    target = storage / "output.rpff"
    text = io.StringIO()
    with redirect_stdout(text):
        project_main([str(path), "--output", str(target)])
    report = json.loads(text.getvalue())
    saved = load_project(target)
    if (report["maximum"] != 8.5 or len(saved.artifacts) != 3 or saved.artifacts[1].payload.value != 8.5
            or load_project(path).artifacts):
        raise RuntimeError("Headless project processing failed the round trip.")
    print("Headless RPFF and Scientific Core OK")

    if find_spec("numpy") is None:
        print("Additional numerical plugin check needs NumPy.")
        return
    import numpy as np
    from vibrational_finder.plugins import PEAK_SHAPE, get_registry
    from vibrational_finder.plugins.peak_shapes import GAUSSIAN_ID

    shape = get_registry().resolve(PEAK_SHAPE, GAUSSIAN_ID).contribution.implementation
    amplitude, derivative, _ = shape.evaluate(np.array([0., 1.]), ())
    if amplitude[0] != 1. or derivative[1] != -amplitude[1]:
        raise RuntimeError("Bundled Gaussian plugin failed without a GUI.")
    print("Headless Gaussian plugin OK")
    if find_spec("scipy") is None:
        print("Additional workflow check needs SciPy.")
        return
    from vibrational_finder.io.workflow_recipe import encode_workflow_recipe
    from vibrational_finder.plugin_api.processing import TRANSFORM_SLOT
    from vibrational_finder.plugin_api.workflow import PipelineBinding, PipelineDefinition, PipelineInput
    from vibrational_finder.plugin_api.workflow import PipelinePort, PipelineStep, StepOutput
    from vibrational_finder.plugin_host.pipeline_transform import NATIVE_NORMALIZATION

    step = PipelineStep("normalize", TRANSFORM_SLOT, NATIVE_NORMALIZATION, {},
                        (PipelineBinding("spectrum", PipelineInput("raw")),), (PipelinePort("transformed", "spectrum"),))
    recipe = PipelineDefinition("test", "Headless", (PipelinePort("raw", "spectrum"),), (step,),
                                (PipelineBinding("result", StepOutput("normalize", "transformed")),))
    workflow = storage / "recipe.json"
    workflow.write_bytes(encode_workflow_recipe(recipe))
    result = storage / "workflow.rpff"
    with redirect_stdout(io.StringIO()):
        project_main([str(path), "--workflow", str(workflow), "--output", str(result)])
    if load_project(result).artifacts[-1].payload.spectrum.y != (0., 1., 3. / 9.5):
        raise RuntimeError("The headless workflow changed scientific results.")
    print("Headless workflow OK")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="raman-check-") as folder:
        check(Path(sys.argv[1]).resolve(), Path(folder))
