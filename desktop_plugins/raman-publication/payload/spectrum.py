"""Nonresonant Stokes postprocessing of supplied, real Raman tensors."""

from dataclasses import dataclass
from math import cos, exp, expm1, isfinite, log, pi, radians, sin, sqrt
import re


AXES = "XYZ"
PORTO = re.compile(r"([+-]?[XYZ])\(([XYZU])([XYZ*])\)([+-]?[XYZ])")


@dataclass(frozen=True)
class Mode:
    frequency: float
    label: str
    tensors: tuple = ()
    model: bool = False
    vibration: str = ""
    symmetry: str = ""
    code: str = ""
    direction: str = ""
    atoms: str = ""
    participation: str = ""


@dataclass(frozen=True)
class Dataset:
    name: str
    source: str
    digest: str
    modes: tuple[Mode, ...]
    note: str = ""
    member: str = ""
    line_shape: str = "Gaussian"


def tensors(value):
    sequence = (list, tuple)
    if not isinstance(value, sequence) or not value:
        raise ValueError("Expected one or more 3 × 3 tensors.")
    if len(value) == 3 and isinstance(value[0], sequence) and len(value[0]) == 3 and not isinstance(value[0][0], sequence):
        value = [value]
    if len(value) > 12:
        raise ValueError("Too many tensors for a single mode.")
    output = []
    for block in value:
        if not isinstance(block, sequence) or len(block) != 3 or any(not isinstance(row, sequence) or len(row) != 3 for row in block):
            raise ValueError("Invalid Raman tensor shape.")
        if any(type(x) not in {float, int} or not isfinite(x) or abs(x) > 1e30 for row in block for x in row):
            raise ValueError("Tensor entries must be finite real numbers.")
        scale = max(1e-20, *(abs(x) for row in block for x in row))
        if any(abs(block[i][j] - block[j][i]) > 1e-6 * scale for i in range(3) for j in range(3)):
            raise ValueError("This mode requires symmetric Raman tensors.")
        output.append(tuple(tuple((block[i][j] + block[j][i]) / 2 for j in range(3)) for i in range(3)))
    return tuple(output)


def porto(value):
    value = "".join(value.upper().replace("−", "-").split())
    value = re.sub(r"([XYZ])\u0305", r"-\1", value)
    parsed = PORTO.fullmatch(value)
    if parsed is None:
        raise ValueError("Use Porto notation such as Z(XY)-Z. U denotes unpolarized input and * denotes no analyzer.")
    incoming, incident, scattered, outgoing = parsed.groups()
    ki, ks = incoming[-1], outgoing[-1]
    if incident == ki or scattered == ks:
        raise ValueError("Polarization must be perpendicular to the beam. Try X(YZ)-X or Z(XY)-Z.")
    first = AXES.replace(ki, "") if incident == "U" else incident
    last = AXES.replace(ks, "") if scattered == "*" else scattered
    return value, tuple(AXES.index(x) for x in first), tuple(AXES.index(x) for x in last)


def rotation(angles):
    x, y, z = (radians(a) for a in angles)
    cx, sx, cy, sy, cz, sz = cos(x), sin(x), cos(y), sin(y), cos(z), sin(z)
    return ((cz*cy, cz*sy*sx - sz*cx, cz*sy*cx + sz*sx),
            (sz*cy, sz*sy*sx + cz*cx, sz*sy*cx - cz*sx),
            (-sy, cy*sx, cy*cx))


def activity(mode, material, incident, scattered, laboratory_axes):
    total = 0.0
    for tensor in mode.tensors:
        if material == "powder":
            mean = sum(tensor[i][i] for i in range(3)) / 3
            anisotropy = 1.5 * sum((tensor[i][j] - (mean if i == j else 0))**2
                                  for i in range(3) for j in range(3))
            total += sum(mean**2 + 4*anisotropy/45 if i == j else anisotropy/15
                         for i in incident for j in scattered)
        else:
            total += sum(sum(laboratory_axes[j][a] * tensor[a][b] * laboratory_axes[i][b]
                             for a in range(3) for b in range(3))**2 for i in incident for j in scattered)
    return total / len(incident)


def simulate(dataset, geometry, material, angles, laser_nm, temperature, width, resolution, profile, step,
             *, instrument_angles=(0., 0., 0.)):
    geometry, incident, scattered = porto(geometry)
    if material not in {"crystal", "powder"} or profile not in {"Gaussian", "Lorentzian"}:
        raise ValueError("Unknown sample or band profile.")
    if (len(angles) != 3 or not all(isfinite(v) and abs(v) <= 3600 for v in angles)
            or not all(isfinite(v) for v in (laser_nm, temperature, width, resolution, step))
            or not 100 <= laser_nm <= 5000 or not 0 <= temperature <= 5000
            or not .05 <= width <= 500 or not 0 <= resolution <= 500 or not .05 <= step <= 15):
        raise ValueError("Check the ranges for angles, laser wavelength, temperature, width and step.")
    modes = [mode for mode in dataset.modes if mode.tensors]
    if not modes:
        raise ValueError("Only mode positions are available. Intensities require Raman tensors.")
    if len({mode.model for mode in modes}) > 1:
        raise ValueError("Compare model and calculated tensors in separate spectra.")
    if len(instrument_angles) != 3 or not all(isfinite(a) and abs(a) <= 3600 for a in instrument_angles):
        raise ValueError("Check the instrument angles.")
    # Columns of each rotation are the local axes in the lab. Express the
    # instrument basis in the crystal frame before projecting the tensor.
    crystal, instrument = rotation(angles), rotation(instrument_angles)
    axes = tuple(tuple(sum(instrument[k][i]*crystal[k][j] for k in range(3)) for j in range(3)) for i in range(3))
    laser = 1e7 / laser_nm
    areas = []
    for mode in modes:
        frequency = mode.frequency
        if frequency >= laser:
            raise ValueError("The Stokes shift must be below the excitation wavenumber.")
        thermal = -1/expm1(-1.438776877 * frequency / temperature) if temperature else 1.0
        areas.append(activity(mode, material, incident, scattered, axes) * ((laser-frequency)/1e4)**4 * thermal/frequency)
    effective = sqrt(width**2 + resolution**2) if profile == "Gaussian" else width + resolution
    end = max(mode.frequency for mode in modes) + 6 * effective
    samples = int(end / step) + 2
    if samples > 32768:
        raise ValueError("Increase the spectrum step. The result is limited to 32,768 points.")
    if step > effective/3:
        raise ValueError("The step must not exceed one third of the effective linewidth.")
    x = [i * step for i in range(samples)]
    y = [0.0] * samples
    half = effective/2
    if profile == "Gaussian":
        coefficient = sqrt(log(2)/pi)/half
        exponent = -log(2)/half**2
        for mode, area in zip(modes, areas):
            for i, v in enumerate(x):
                y[i] += area * coefficient * exp(exponent * (v-mode.frequency)**2)
    else:
        for mode, area in zip(modes, areas):
            for i, v in enumerate(x):
                y[i] += area * half / (pi*((v-mode.frequency)**2 + half**2))
    settings = dict(geometry=geometry, sample_form=material, orientation_x_deg=angles[0],
                    instrument_x_deg=instrument_angles[0], instrument_y_deg=instrument_angles[1],
                    instrument_z_deg=instrument_angles[2],
                    orientation_y_deg=angles[1], orientation_z_deg=angles[2], laser_nm=laser_nm,
                    temperature_K=temperature, linewidth_cm1=width, instrument_fwhm_cm1=resolution,
                    effective_fwhm_cm1=effective, profile=profile, sampling_cm1=step,
                    source_sha256=dataset.digest, tensor_method="model" if modes[0].model else "supplied",
                    mode_count=len(modes), modes_without_tensors=len(dataset.modes)-len(modes))
    return x, y, tuple(zip(modes, areas)), settings
