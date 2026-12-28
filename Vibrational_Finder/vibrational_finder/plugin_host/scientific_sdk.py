"""Trusted host integrations only. External methods keep their scoped, detached inputs."""
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.core.scientific_core_runtime import require_scientific_core
from vibrational_finder.core.task_runtime import PYTHON_WORKER_SLOTS, resource_host, run_python_worker

require_scientific_core()
from scientific_core.sdk import Application


@dataclass(frozen=True)
class InstrumentProject:
    session: object
    journal: object
    resources: object
    directory: Path

    def start(self, action, command_id, expected, parameters=None, *, memory_bytes=0):
        """Return a task. The host polls it and explicitly commits a ready result."""
        return self.session.start_action(action, command_id, expected, parameters,
                                         host=resource_host(), memory_bytes=memory_bytes)

    def receipt(self, command):
        """A missing link is valid for plain edits and journals written before beta 7."""
        receipt = self.session.command_receipt(command)
        if receipt is None:
            raise RuntimeError("Missing confirmation receipt.")
        run = self.session.command_run(command)
        return receipt, run.run_id if run is not None else None

    def confirm(self, queue, proposal):
        """Call only after user confirmation. A crash leaves a replayable receipt request."""
        pending = self.directory / "confirmed"
        pending.mkdir(exist_ok=True)
        command = uuid4().hex
        queue.save_acceptance(proposal, pending / (command + ".json"), command_id=command)
        self.recover_confirmed()
        return self.receipt(command)[0]

    def recover_confirmed(self):
        pending = self.directory / "confirmed"
        return self.session.recover_pending_previews(pending) if pending.is_dir() else ()

    def run_external(self, argv, *, slots=None, memory_bytes, timeout, stdout=None,
                     stderr=None, cancelled=None):
        """Explicit slots count all native threads. Default Python jobs include Windows helpers."""
        from scientific_core.resources import Resources

        python = slots is None and isinstance(argv, (list, tuple)) and argv and argv[0] == sys.executable
        if slots is None:
            slots = PYTHON_WORKER_SLOTS if python else 1

        def execute(ctx):
            if python:
                return run_python_worker(ctx, argv[1:], cwd=self.directory, stdout=stdout, stderr=stderr)
            return ctx.run_external(argv, cwd=self.directory, stdout=stdout, stderr=stderr)

        return self.resources.run(execute, request=Resources(slots, memory_bytes),
                                  timeout=timeout, admission_timeout=5., cancelled=cancelled)

    def frame_pool(self, frame_bytes, *, count=2):
        """Use as a context manager. Retained snapshots hold their own memory grant."""
        return self.resources.buffer_pool(frame_bytes, count=count)

    def recording(self, stream_id, channels, capacity, *, create=False, **options):
        """Open an instrument FIFO with a durable cursor and explicit loss reporting."""
        return self.resources.recording(self.directory / "streams", stream_id, tuple(channels),
                                        capacity, create=create, **options)

    def plan(self, name, *, rule, limits, authorize, steps=None, cache=None):
        return self.journal.app.adaptive_workflow(
            self.journal, "raman", name, rule=rule, limits=limits, resources=self.resources,
            authorize=authorize, steps=steps, cache=cache)


@contextmanager
def instrument_project(directory, *, create=False, configure=None):
    """Use a dedicated local directory owned by the instrument, separate from user documents."""
    root = Path(directory)
    with ExitStack() as stack:
        if create:
            root.mkdir(parents=True, exist_ok=True)
            app = stack.enter_context(Application(history_host=resource_host()))
            app.store.create("raman")
            journal = stack.enter_context(app.create_journal(root / "journal"))
        else:
            journal = stack.enter_context(Application.open_journal(root / "journal", history_host=resource_host()))
            app = journal.app
        if configure is not None:
            configure(app)
        session = stack.enter_context(journal.project("raman"))
        project = InstrumentProject(session, journal, app.resources(resource_host()), root)
        if not create:
            project.recover_confirmed()
        yield project


def trace_value(path, ref, index, *, expected_id, authorize):
    """Follow only dependencies declared by the producing method, with caller access checks."""
    with TemporaryDirectory() as work:
        root = Path(work) / "journal"
        Application.restore_project_file(path, root, expected_id=expected_id)
        with Application.open_journal(root, embedded=True, history_host=resource_host()) as journal:
            return journal.app.trace_value(ref, index, authorize=authorize)


def export_grid(path, blocks, labels, vectors, *, dtype="f64", missing=None, sigma=None, unknown=None):
    """Standalone instrument data file. Blocks are little-endian, masks are flat, one byte per cell."""
    from vibrational_finder.io.core_project import new_writer

    with TemporaryDirectory() as work, ExitStack() as stack:
        writer = new_writer(stack, Path(work))
        ref = writer.grid("signal", blocks, dtype, labels, vectors, missing=missing, sigma=sigma, unknown=unknown)
        writer.publish("acquire", ref)
        return ref, writer.journal.save_project_file(Path(path))["file_id"]


def read_grid(path, ref, region, *, expected_id, max_bytes=64 << 20):
    """Return a window together with its matching mask, errors and physical coordinates."""
    with Application.open_project_file(path, expected_id=expected_id) as file:
        grid = file.grid(ref)
        if grid is None or len(region) != len(grid.coordinates):
            raise ValueError("Expected one slice for each grid axis.")

        def read(key, slices):
            nonlocal max_bytes
            if key is not None:
                raw = file.read_array(key, slices, max_output_bytes=max_bytes).payload
                max_bytes -= len(raw)
                return raw

        return dict(signal=read(ref, region), missing=read(grid.missing, region),
                    sigma=read(grid.uncertainty, region), unknown=read(grid.unknown, region),
                    coordinates=tuple(read(key, (s,)) for key, s in zip(grid.coordinates, region)))


def inspect_cell(path, index, *, name="signal", trace=True):
    """Inspect one cell in an explicitly selected local file without guessing dependencies."""
    from struct import unpack
    from math import isfinite

    with Application.open_project_file(path) as file:
        choices = [(r, d, labels) for r, d, labels in file.arrays() if r.object_id.value == name]
        if len(choices) != 1:
            raise ValueError("Choose a calibrated grid.")
        ref, desc, labels = choices[0]
        grid = file.grid(ref)
        if (grid is None or labels is None or desc.dtype not in ("f32", "f64")
                or len(index) != len(desc.shape) or any(type(i) is not int or not 0 <= i < n
                                                        for i, n in zip(index, desc.shape))):
            raise ValueError("Invalid grid or sample index.")
        expected = file.info()["file_id"]
        layouts = {r: d for r, d, _ in file.arrays()}
        permitted = set(layouts)

    region = tuple(slice(i, i+1) for i in index)
    data = read_grid(path, ref, region, expected_id=expected, max_bytes=4096)

    def number(key, raw):
        layout = layouts[key]
        code = {"f64": "d", "f32": "f"}.get(layout.dtype)
        if not code or len(raw) != {"d": 8, "f": 4}[code]:
            raise ValueError("Unsupported grid precision.")
        value, = unpack(("<" if layout.byte_order == "little" else ">") + code, raw)
        if not isfinite(value):
            raise ValueError("Invalid grid value.")
        return value

    missing = bool(data["missing"] and any(data["missing"]))
    unknown = bool(data["unknown"] and any(data["unknown"]))
    origins = (trace_value(path, ref, index, expected_id=expected, authorize=permitted.__contains__)
               if trace else ())
    return dict(index=index, revision=ref.revision_id.value, unit=labels.unit, missing=missing,
                value=None if missing else number(ref, data["signal"]),
                sigma=None if missing or unknown or not grid.uncertainty else number(grid.uncertainty, data["sigma"]),
                coordinates=[dict(axis=a.quantity, unit=a.unit, value=number(k, raw))
                             for a, k, raw in zip(labels.axes, grid.coordinates, data["coordinates"], strict=True)],
                origins=[dict(object=o.ref.object_id.value, revision=o.ref.revision_id.value,
                              region=o.region.ranges if o.region else None, run=o.run.run_id if o.run else None)
                         for o in origins])



def developer_manifest():
    """Describe the installed shell in an empty workspace without exporting user data."""
    from contextlib import closing
    from scientific_core.developer_kit import build_contract, operation_template
    from vibrational_finder.interface_model.workbench import CoreWorkbench
    from vibrational_finder.metadata import APP_VERSION
    from vibrational_finder.project_state import VibrationalProjectState
    from vibrational_finder.core.scientific_core_runtime import CORE_VERSION
    from vibrational_finder.services.core_intensity_summary import INTENSITY_SUMMARY, register_summary

    from vibrational_finder.plugin_api.search import STAGES
    from vibrational_finder.plugin_api.artifacts import ARTIFACT_KINDS
    from vibrational_finder.plugin_api.project_storage import BLOCK_BYTES, PROJECT_SCOPES

    with closing(CoreWorkbench(VibrationalProjectState())) as workbench:
        register_summary(workbench.app, INTENSITY_SUMMARY)
        catalog = workbench.app.catalog()
        for contract in catalog["contracts"]:
            build_contract(contract)
        actions = {
            scope: [{key: value for key, value in row.items() if key not in ("enabled", "reason")}
                    for row in group["actions"]]
            for scope, group in workbench.action_catalog().items()
        }
        return dict(format=1, raman=APP_VERSION, core=CORE_VERSION, actions=actions,
                    contracts=catalog["contracts"], schemas=catalog["schemas"],
                    search=dict(version=1, runtime="trusted_python", activation="restart",
                                stages={slot: dict(interface=f"{cls.__module__}.{cls.__name__}", method=method)
                                        for slot, (cls, method) in STAGES.items()}),
                    instrument=dict(version=1, runtime="trusted_host_only",
                                    interface=f"{InstrumentProject.__module__}.InstrumentProject",
                                    methods=["start", "receipt", "confirm", "recover_confirmed",
                                             "frame_pool", "recording", "run_external", "plan"],
                                    receipt=["journal_receipt", "optional_run_id"],
                                    publication="session.publish_result",
                                    resources=["run_blocks", "memory_status"]),
                    project_storage=dict(section="plugin_data", version=1, slot="ui.action",
                                         publish=sorted(ARTIFACT_KINDS), publish_map="NPY (Y, X, shift)",
                                         policy="Standard results first. Only plugin-specific data in plugin_data.",
                                         scopes=list(PROJECT_SCOPES), max_read_bytes=BLOCK_BYTES,
                                         interface="vibrational_finder.plugin_api.project_storage.ProjectStorage"),
                    template=operation_template("example.raman.method"))


def map_plan(workspace, image, box, *, previous=None):
    """Window a Core virtual image with the same half-open XY boxes as the map editor."""
    from scientific_core.graphics import ImageLayer

    x, y, right, bottom = box
    rows, columns = image.shape
    if not (0 <= x < right <= columns and 0 <= y < bottom <= rows):
        raise ValueError("Map window outside the image.")
    return workspace.plan(previous, image=ImageLayer(image, (slice(y, bottom), slice(x, right))))


def volume_surface(key, x_um, y_um, z_um, values, *, height=0.0):
    """Build a calibrated 3D slice. Optional relief is in micrometres per intensity unit."""
    from scientific_core.graphics import Graphic, Geometry

    width, rows = len(x_um), len(y_um)
    if min(width, rows) < 2 or len(values) != rows or any(len(row) != width for row in values):
        raise ValueError("Expected a rectangular XY slice with at least two samples per axis.")
    vertices = tuple((float(x), float(y), float(z_um) + height * float(values[j][i]))
                     for j, y in enumerate(y_um) for i, x in enumerate(x_um))
    triangles = []
    for j in range(rows - 1):
        checkpoint()
        for i in range(width - 1):
            a = j * width + i
            b = a + width
            triangles.extend(((a, a+1, b), (b, a+1, b+1)))
    return Graphic(key, Geometry("mesh", vertices, tuple(triangles)), layer="raman")
