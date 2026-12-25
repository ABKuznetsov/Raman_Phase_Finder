"""A short-lived Finder process with its own training profile."""
from __future__ import annotations

import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from vibrational_finder.core.app_paths import host_root, raman_profile_root
from vibrational_finder.core.cache import app_cache_dir


def launch_demo(frontend):
    from vibrational_finder.interface_model.language import current_language

    env = os.environ.copy()
    for key in tuple(env):
        if key.startswith("IR_RAMAN_PHASE_FINDER_") and key.endswith("_FILE"):
            env.pop(key)
    env.update(RAMAN_UI_LANGUAGE=current_language(), RAMAN_LEARNING_DEMO="1",
               IR_RAMAN_OFFLINE="1", IR_RAMAN_CHECK_UPDATES="0")
    env["PYTHONPATH"] = os.pathsep.join([str(Path(__file__).resolve().parents[2]),
                                        str(host_root() / "Vibrational_Finder"), *sys.path[1:]])
    return subprocess.Popen(
        [sys.executable, "-BP", "-m", "vibrational_finder.apps.learning_demo", frontend],
        cwd=host_root(), env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def configure(folder):
    sci = folder / "Sci"
    profile = raman_profile_root(sci)
    data = profile / "data"
    cache = data / "cache"
    cache.mkdir(parents=True)
    os.environ.update(
        RAMAN_LEARNING_DEMO="1", IR_RAMAN_SCI_ROOT=str(sci), IR_RAMAN_DATA_DIR=str(data),
        IR_RAMAN_PHASE_FINDER_CACHE_DIR=str(cache), IR_RAMAN_LOG_DIR=str(profile / "logs"),
        IR_RAMAN_OFFLINE="1", IR_RAMAN_CHECK_UPDATES="0", MPLCONFIGDIR=str(cache / "mpl"),
        NUMBA_CACHE_DIR=str(cache / "numba"), SCIENTIFIC_CORE_UARM_DIR=str(cache / "uarm"),
        TMP=str(cache), TEMP=str(cache), TMPDIR=str(cache),
    )
    tempfile.tempdir = str(cache)
    return data


def prepare(data):
    from vibrational_finder.instruments import Instruments, acquisition
    from vibrational_finder.io.project_io import save_project
    from vibrational_finder.models import ObservedSpectrum, SignalKind
    from vibrational_finder.project_model import append_observed_spectrum
    from vibrational_finder.project_state import VibrationalProjectState
    from vibrational_finder.services.local_reference_catalog import LocalReferenceCatalog

    project = VibrationalProjectState()
    Instruments().change("Demo 532", "532")
    catalog = LocalReferenceCatalog()
    x = list(range(100, 1101))
    profiles = []
    for label, peaks in (("A", [(210, 62), (415, 100), (840, 78)]),
                         ("B", [(320, 55), (590, 100), (930, 81)])):
        y = [sum(height * math.exp(-0.5 * ((v-center)/5)**2) for center, height in peaks) for v in x]
        profiles.append(y)
        catalog.save_user_card({
            "format": "vibrational-reference", "version": 2, "kind": "raman",
            "metadata": {"name": "Demo " + label, "laser_nm": "532"},
            "profiles": [{"id": "demo-" + label, "x": x, "y": y, "x_unit": "cm-1", "y_unit": "a.u."}],
            "bands": [{"position_cm1": center, "intensity": height} for center, height in peaks],
        })
    for name, a, b in (("Demo A+B", 1.0, 0.6), ("Demo B+A", 0.3, 1.1)):
        y = [a*i + b*j + 2 + 0.004*v for v, i, j in zip(x, *profiles)]
        trace = ObservedSpectrum(name=name, kind=SignalKind.RAMAN, x=x.copy(), y=y)
        append_observed_spectrum(project, trace)
        project.sample_metadata[trace.id] = acquisition("Demo 532", "532")
    project.active_spectrum_key = project.spectrum_order_ids[0]
    return save_project(project, data / "Demo.rpff")


def main():
    with tempfile.TemporaryDirectory(dir=app_cache_dir(), prefix="raman-demo-") as folder:
        data = configure(Path(folder))
        from vibrational_finder.apps.finder_gui_release import main as start
        project = prepare(data)
        return start(["--frontend", *sys.argv[1:], "--", str(project)])


if __name__ == "__main__":
    raise SystemExit(main())
