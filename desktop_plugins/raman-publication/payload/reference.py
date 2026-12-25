"""A portable Raman reference from the unscaled calculation, never from display rows."""
import json
from pathlib import PureWindowsPath
import re

from .mode_display import assignment


def reference_json(dataset, params, x, y, areas):
    geometry = params["geometry"]
    conditions = {key: params[key] for key in ("laser_nm", "temperature_K", "sample_form", "geometry",
                  "linewidth_cm1", "effective_fwhm_cm1", "profile", "sampling_cm1", "instrument_fwhm_cm1",
                  "intensity_model", "tensor_method", "frequency_source", "motion_source", "shell_ratio")
                  if key in params}
    for prefix in ("instrument", "orientation"):
        for axis in "xyz":
            key = f"{prefix}_{axis}_deg"
            conditions[key] = params[key]
    if "(" in geometry:
        conditions.update(acquisition_mode=geometry, polarization=geometry.split("(")[1].split(")")[0])
    conditions["orientation"] = "XYZ (°) " + ", ".join(str(params[f"orientation_{a}_deg"]) for a in "xyz")
    model = params.get("tensor_method") == "model"
    notes = ("Phonon positions only. Intensities are unknown." if not y else
             "Model intensities. Mode assignments are tentative." if model else
             "Calculated from supplied Raman tensors.")
    metadata = dict(name=dataset.name, origin="calculation", notes=notes, **conditions)
    if re.fullmatch(r"(?:[A-Z][a-z]?|[()0-9])+", dataset.name) and any(c.isupper() for c in dataset.name):
        metadata["formula"] = dataset.name
    source = dict(id="dft", type="calculation", citation="DFT → Raman · " + PureWindowsPath(dataset.source).name,
                  sha256=dataset.digest, archive_member=dataset.member)
    profiles = []
    if y:
        profiles.append(dict(id="raman", x=x, y=y, x_unit="cm-1", y_unit="a.u.",
                             source_ids=["dft"], conditions=conditions))
    maximum = max((value or 0. for _, value in areas), default=0.)
    bands = []
    for mode, value in areas:
        details = dict(label=mode.label, participation_text=mode.participation)
        if mode.tensors:
            details["model_tensors" if mode.model else "raman_tensors_A2_sqrt_u"] = mode.tensors
        text = assignment(mode, False)
        if not mode.vibration:
            details["auto_assignment"] = text
        band = dict(position_cm1=mode.frequency, symmetry=mode.symmetry, mode=mode.code,
                    assignment=text, atoms=mode.atoms, direction=mode.direction,
                    source_ids=["dft"], raman_publication=details)
        if value is not None:
            band.update(profile_id="raman", integrated_area=value, fwhm_cm1=params["effective_fwhm_cm1"],
                        intensity=100 * (value / maximum) if maximum else 0., intensity_label="S, %")
        bands.append(band)
    return json.dumps(dict(format="vibrational-reference", version=2, kind="raman", metadata=metadata,
                           sources=[source], source_ids=["dft"], profiles=profiles, bands=bands),
                      allow_nan=False, ensure_ascii=False, separators=(",", ":"))
