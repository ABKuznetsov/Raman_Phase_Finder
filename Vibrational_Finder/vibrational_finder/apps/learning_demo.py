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


def demo_maps():
    """Offline excerpts, with attribution and reduction details in the archive."""
    import json
    from hashlib import sha256
    from uuid import uuid4
    from zipfile import ZipFile
    from vibrational_finder.services.project_maps import MapData, MapLayer, _Scratch, intensity_image

    resources = Path(__file__).resolve().parents[1] / "resources"
    source = resources / "raman-demo.zip"
    if not source.exists():
        from base64 import b64decode
        from io import BytesIO
        source = BytesIO(b64decode((resources / "raman-demo-base64.txt").read_bytes(), validate=True))
    with ZipFile(source) as archive:
        axis = tuple(json.loads(archive.read("axis.json")))
        for name, depths in (("THP-1 002", ()), ("THP-1 003", tuple(range(-4, 6)))):
            scratch = _Scratch()
            keys = []
            size = 20 * len(axis) * 4
            with archive.open(name + ".f32") as stream:
                for _ in range(20 * (len(depths) or 1)):
                    row = stream.read(size)
                    if len(row) != size:
                        raise ValueError("Incomplete Raman demo map.")
                    scratch.file.write(row)
                    keys.append(sha256(row).hexdigest())
            scratch.file.flush()
            data = MapData(uuid4().hex, name, (20, 20, len(axis)), "f32", axis, (1.25, 1.25),
                           tuple(keys), scratch, depths, 4 if depths else 0)
            band = (2900., 2970.)
            yield MapLayer(data, band, (8, 8, 12, 12), intensity_image(data, band))


def phase_demo(project):
    """Three known synthetic components, without a search or invented scores."""
    from array import array
    from hashlib import sha256
    from uuid import uuid4
    from vibrational_finder.models import (ObservedSpectrum, SignalKind, CompoundCandidate,
        SpectralBand, MatchScore, VibrationalMatchResult)
    from vibrational_finder.profile_state import SpectrumProfileState
    from vibrational_finder.project_model import append_observed_spectrum
    from vibrational_finder.services.project_maps import MapData, MapLayer, _Scratch, intensity_image
    from vibrational_finder.services.volume_section import volume_mean

    axis = tuple(range(100,1001,5))
    components = (("α","#1266cc",(315,530,825)),("β","#cb3255",(470,205,740)),
                  ("γ","#00836c",(680,390,915)))
    profiles, results = [], []
    for label,color,centers in components:
        bands = [SpectralBand(float(x),h) for x,h in zip(centers,(100.,58.,42.))]
        profiles.append([sum(b.intensity*math.exp(-.5*((x-b.position)/9)**2) for b in bands) for x in axis])
        key = "demo-" + label
        candidate = CompoundCandidate(key,"demo",key,label,kind=SignalKind.RAMAN)
        results.append(VibrationalMatchResult(candidate,MatchScore(),reference_bands=bands,
                                              selection_origin="Manual selection"))
        project.candidate_colors[key] = color
    scratch,keys = _Scratch(),[]
    for k in range(-12,13):
        for j in range(-12,13):
            row = array("f")
            for i in range(-12,13):
                x,y,z = i/12,j/12,k/12
                def blob(a,b,c,u,v,w):
                    return math.exp(-1.45*(((x-a)/u)**2+((y-b)/v)**2+((z-c)/w)**2))
                a = blob(-.44+.13*math.sin(5*y),-.16,.12+.38*y,.39,.68,.47)+.66*blob(.6,.52,-.44,.25,.28,.32)
                b = blob(.35,.27+.22*x,.17,.54,.36,.55)+.72*blob(-.52,-.65,-.56,.35,.24,.29)
                c = blob(.35+.13*math.cos(6*z),-.43,-.21,.44,.33,.61)+.71*blob(-.3,.55,-.32,.33,.31,.35)
                row.extend(a*r+b*g+c*h for r,g,h in zip(*profiles))
            if sys.byteorder!="little":
                row.byteswap()
            scratch.file.write(row)
            keys.append(sha256(row).hexdigest())
    scratch.file.flush()
    cube = MapData(uuid4().hex,"Demo 3D · α β γ",(25,25,len(axis)),"f32",axis,(1.,1.),
                   tuple(keys),scratch,tuple(range(-12,13)),12)
    band = (305.,325.)
    trace = ObservedSpectrum(list(axis),list(volume_mean(cube)),SignalKind.RAMAN,cube.name+" · XYZ")
    append_observed_spectrum(project,trace)
    project.sample_metadata[trace.id] = dict(map_id=cube.uid,map_revision=cube.revision,map_name=cube.name,
        roi_xyxy_exclusive="0,0,25,25",aggregation="mean_xyz",z_count="25")
    project.profile_states[trace.id] = SpectrumProfileState(spectrum=trace,selected_results=results,
        visible_selected_candidate_keys={result.candidate.key for result in results})
    return MapLayer(cube,band,cube.extent,intensity_image(cube,band))


def map_demo():
    """Standalone, unsaved project. Never edit user libraries or preferences."""
    from vibrational_finder.project_state import VibrationalProjectState
    project = VibrationalProjectState()
    project.maps = (phase_demo(project), *demo_maps())
    from vibrational_finder.interface_model.language import tr
    project.tree_notes["project:" + project.project_id] = (
        "THP-1 002 (Z = 0 µm), THP-1 003 (−4…+5 µm) · 532 nm · 2×2 px × 4 " + tr("channels") + " · 600–3180 cm⁻¹\n"
        "Kallepitis et al. (2017) · https://doi.org/10.5281/zenodo.256329 · CC BY 4.0"
    )
    project.active_spectrum_key = project.spectrum_order_ids[0]
    return project


def prepare(data):
    from vibrational_finder.instruments import Instruments, acquisition
    from vibrational_finder.io.project_io import save_project
    from vibrational_finder.models import ObservedSpectrum, SignalKind
    from vibrational_finder.project_model import append_observed_spectrum
    from vibrational_finder.services.local_reference_catalog import LocalReferenceCatalog

    project = map_demo()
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
    project.active_spectrum_key = project.spectrum_order_ids[1]
    return save_project(project, data / "Demo.rpff")


def main():
    with tempfile.TemporaryDirectory(dir=app_cache_dir(), prefix="raman-demo-") as folder:
        data = configure(Path(folder))
        from vibrational_finder.apps.finder_gui_release import main as start
        project = prepare(data)
        return start(["--frontend", *sys.argv[1:], "--", str(project)])


if __name__ == "__main__":
    raise SystemExit(main())
