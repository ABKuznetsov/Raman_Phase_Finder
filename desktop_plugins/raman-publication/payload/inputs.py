"""Readers of published results. Archive members are read as data only."""

from dataclasses import replace
from hashlib import file_digest
import json
import lzma
import re
from math import isfinite
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
import tarfile
from zipfile import ZipFile

from .spectrum import Dataset, Mode, tensors


MAX_TEXT = 12 * 1024**2


def _assignment(record):
    for key in ("vibration_type", "assignment", "vibration", "description"):
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            return " ".join(value.split())[:128]
    return ""


def _metadata(record, info):
    def field(name):
        value = record.get(name) or info.get(name)
        return " ".join(value.split())[:128] if isinstance(value, str) else ""

    weights = info.get("participation", record.get("participation"))
    shares = []
    if isinstance(weights, dict):
        shares = sorted(((v, k) for k, v in weights.items() if isinstance(v, (int, float))
                         and .001 <= v <= 1.00001 and re.fullmatch("[A-Z][a-z]?", k)), reverse=True)
    return dict(symmetry=field("symmetry"), code=field("mode"), direction=field("direction"),
                atoms=field("atoms") or field("group") or " ".join(k for v, k in shares)[:128],
                participation=", ".join(f"{k} {v:.1%}" for v, k in shares)[:128])


def modes_from_card(doc):
    if doc.get("format") != "vibrational-reference" or doc.get("kind") != "raman":
        raise ValueError("Expected a vibrational-reference Raman card.")
    meta = doc.get("metadata", {})
    bands = doc.get("bands", [])
    if not isinstance(bands, list) or len(bands) > 1000:
        raise ValueError("The card must contain at most 1,000 bands.")
    modes = []
    for band in bands:
        info = band.get("raman_publication", band.get("amcr", {}))
        value = info.get("raman_tensors_A2_sqrt_u")
        model = value is None and "model_tensors" in info
        if value is None and model:
            value = info["model_tensors"]
        label = " ".join(str(band[key]) for key in ("symmetry", "mode") if band.get(key))
        motion = _assignment(band) or _assignment(info)
        fields = _metadata(band, info)
        if "raman_publication" in band:
            label = str(info.get("label") or label)[:128]
            fields["participation"] = str(info.get("participation_text") or "")[:128]
            if info.get("auto_assignment") == motion:
                motion = ""
        modes.append(Mode(float(band["position_cm1"]), label, tensors(value) if value is not None else (), model,
                          motion, **fields))
    return str(meta.get("name") or meta.get("formula") or "Raman"), modes


def mode_document(doc):
    if doc.get("schema") != "raman-tensors-v1":
        raise ValueError("Expected a JSON document with the raman-tensors-v1 schema.")
    items = doc.get("modes", [])
    if not isinstance(items, list) or len(items) > 1000:
        raise ValueError("At most 1,000 modes are supported.")
    method = doc.get("tensor_method", "supplied")
    if method not in {"supplied", "model"}:
        raise ValueError("tensor_method must be supplied or model.")
    modes = []
    for item in items:
        value = item.get("tensors")
        if value is None:
            value = item.get("tensor")
        modes.append(Mode(float(item["frequency_cm1"]), str(item.get("label") or item.get("symmetry") or item.get("mode") or ""),
                          tensors(value) if value is not None else (), method == "model", _assignment(item),
                          **_metadata(item, {})))
    return str(doc.get("name") or "Raman"), modes


def harmonic_modes(content):
    rows = content.decode("utf-8").splitlines()
    if len(rows) < 4:
        raise ValueError("Incomplete ALAMODE table.")
    labels = rows[0].lstrip("#").split()
    coords = rows[1].lstrip("#").split()
    if "GAMMA" not in labels or len(labels) != len(coords) or "[cm^-1]" not in rows[2]:
        raise ValueError("Expected a Γ point and frequencies in cm⁻¹ in the ALAMODE table.")
    gamma = float(coords[labels.index("GAMMA")])
    for row in rows[3:]:
        fields = row.split()
        if fields and abs(float(fields[0]) - gamma) <= 1e-6:
            return [Mode(float(v), f"Γ {i}") for i, v in enumerate(fields[1:], 1)]
    raise ValueError("No Γ row in the .bands table.")


def qe_modes(content):
    rows = content.decode("utf-8").splitlines()
    if "[cm-1]" not in rows[0] or "IR" not in rows[0]:
        raise ValueError("Expected a QE mode table with frequencies in cm⁻¹.")
    return [Mode(float(f[1]), f"Γ {f[0]}") for row in rows[1:] if (f := row.split()) and f[0].isdigit()]


def _with_motion(modes, raw, poscar=None, header=None, *, estimate_bonds=True, group=0, use_evec=False):
    """Validate a whole Γ block, never mix .bands with a different set of eigenvalues."""
    if not raw or len(modes) % 3 or len(modes) > 1000:
        return modes
    try:
        content = raw.decode("ascii").splitlines()
        declared = next((s for s in content[:32] if s.startswith("# Number of phonon modes:")), None)
        if declared and int(declared.split(":")[1]) != len(modes):
            return modes
        lines = iter(content)
        for line in lines:
            if line.startswith("## kpoint"):
                q = [float(x) for x in line.split(":")[1].split()]
                if len(q) == 3 and all(abs(x) < 1e-8 for x in q):
                    break
        else:
            return modes
        result, vectors = [], []
        for number, mode in enumerate(modes, 1):
            row = next(line for line in lines if line.strip()).split()
            if row[:2] != ["###", "mode"] or int(row[2]) != number:
                return modes
            eigenvalue = float(row[-1])
            frequency = abs(eigenvalue)**0.5 * 109737.31568
            if not isfinite(frequency) or frequency > 12000:
                return modes
            if use_evec:
                mode = replace(mode, frequency=frequency if eigenvalue >= 0 else -frequency)
            elif abs(frequency - abs(mode.frequency)) > max(.01, .00001 * frequency):
                return modes
            power = [0., 0., 0.]
            vector = []
            for index in range(len(modes)):
                real, imag = map(float, next(lines).split())
                power[index % 3] += real * real + imag * imag
                vector.append((real, imag))
            total = sum(power)
            if not isfinite(total) or abs(total-1) > .001:
                return modes
            vectors.append(vector)
            # Axes with at least 20% of the squared vector norm, in the file frame.
            axes = "".join(axis for axis, value in zip("XYZ", power) if value >= .2 * total)
            result.append(replace(mode, direction=axes))
        if poscar and header:
            from .bond_model import estimate
            return estimate(result, vectors, content[:32], poscar, header, group, estimate_bonds)
        return result
    except (ValueError, StopIteration, IndexError, OverflowError):
        return modes


def tar_tables(path, *, estimate_bonds=False, use_evec=False):
    selected, vectors, cells = {}, {}, {}
    total = 0
    with tarfile.open(path, mode="r|*") as archive:
        for i, member in enumerate(archive):
            total += member.size
            if i > 12000 or total > 768 * 1024**2:
                raise ValueError("The archive exceeds the processing limit.")
            if not member.isfile():
                continue
            components = PurePosixPath(member.name).parts
            if ".." in components or not components:
                continue
            if len(member.name) <= 256 and (
                    components[-3:] == ("structures", "relaxed", "POSCAR.prim")
                    or components[-2:] == ("force_constants", "fc2.log")
                    or (len(components) >= 2 and components[-2] == "force_constants"
                        and re.fullmatch(r"FC2(?:_sc_\d+x\d+x\d+)?\.xml", components[-1]))):
                key = PurePosixPath(member.name)
                if key in cells:
                    cells[key] = None
                elif len(cells) < 12:
                    # The XML header maps atom indices. Do not read the force constants.
                    cells[key] = archive.extractfile(member).read(1024**2)
                continue
            if (len(components) >= 2 and member.name.endswith(".evec") and len(member.name) <= 256
                    and re.fullmatch(r"harmonic(?:_sc_\d+x\d+x\d+)?", components[-2])):
                if member.name in vectors:
                    vectors[member.name] = None
                elif len(vectors) < 8 and member.size <= MAX_TEXT:
                    vectors[member.name] = archive.extractfile(member).read()
                continue
            if (len(components) >= 2 and member.name.endswith(".bands")
                    and re.fullmatch(r"harmonic(?:_sc_\d+x\d+x\d+)?", components[-2])):
                kind = components[-2]
            elif len(components) >= 2 and components[-2] == "PHonons" and components[-1] == "IR_q110.dat":
                kind = "qe"
            else:
                continue
            if kind in selected or member.size > MAX_TEXT or len(selected) >= 8 or len(member.name) > 256:
                raise ValueError("Duplicate tables of the same kind or a table exceeding the size limit.")
            selected[kind] = (member.name, archive.extractfile(member).read())
    if not selected:
        raise ValueError("No supported QE IR_q110.dat or ALAMODE harmonic/*.bands in this archive.")
    for kind in sorted(selected):
        member, raw = selected[kind]
        if kind == "qe":
            yield member, path.name.split(".")[0], qe_modes(raw), "Quantum ESPRESSO · Γ с пределом LO/TO вдоль направления (1 1 0) dynmat.x."
        else:
            cell = "" if kind == "harmonic" else " · " + kind.removeprefix("harmonic_sc_").replace("x", "×")
            folder = PurePosixPath(member).parent.parent
            log = cells.get(folder / "force_constants/fc2.log") or b""
            match = re.search(rb"Space group\s*:[^\n(]*\(\s*(\d+)\)", log)
            modes = _with_motion(harmonic_modes(raw), vectors.get(member[:-6] + ".evec"),
                                 cells.get(folder / "structures/relaxed/POSCAR.prim"),
                                 cells.get(folder / "force_constants" / ("FC2" + kind[8:] + ".xml")),
                                 estimate_bonds=estimate_bonds, group=int(match[1]) if match else 0,
                                 use_evec=use_evec)
            if use_evec:
                if not all(m.direction for m in modes):
                    continue
                member = member[:-6] + ".evec"
            yield member, f"{PurePosixPath(member).stem}{cell}", modes, f"ALAMODE · Γ · {kind}."


def phonopy_modes(path):
    try:
        import phonopy
        import yaml
    except ImportError as exc:
        raise ValueError("Recovering Γ from Phonopy forces requires phonopy in the Raman environment. Reference cards and frequency tables can be opened without it.") from exc
    with ZipFile(path) as archive:
        names = [x for x in archive.infolist() if PurePosixPath(x.filename).name == "phonopy_params.yaml.xz"]
        if len(names) != 1 or names[0].file_size > MAX_TEXT:
            raise ValueError("The ZIP must contain a single phonopy_params.yaml.xz.")
        with archive.open(names[0]) as packed, lzma.LZMAFile(packed) as stream:
            raw = stream.read(MAX_TEXT + 1)
    if len(raw) > MAX_TEXT:
        raise ValueError("The Phonopy parameter file is too large.")
    data = yaml.safe_load(raw)
    for section in ("primitive_cell", "supercell"):
        if not 0 < len(data.get(section, {}).get("points", [])) <= 512:
            raise ValueError("Invalid Phonopy cell size.")
    if "force_constants" not in data and not data.get("displacements"):
        raise ValueError("Phonopy parameters contain neither forces nor force constants.")
    with TemporaryDirectory(prefix="raman-phonopy-") as tmp:
        yaml_path = Path(tmp) / "phonopy_params.yaml"
        yaml_path.write_text(yaml.safe_dump(data), encoding="utf-8")
        phonon = phonopy.load(yaml_path, produce_fc=True)
    phonon.run_qpoints([[0, 0, 0]])
    frequencies = phonon.qpoints.frequencies[0] if hasattr(phonon, "qpoints") else phonon.get_qpoints_dict()["frequencies"][0]
    return [Mode(float(v) * 33.35640952, f"Γ {i}") for i, v in enumerate(frequencies, 1)]


def load(path):
    return load_variants(path)[0]


def load_variants(path, *, estimate_bonds=False, use_evec=False):
    path = Path(path)
    source = path.name
    name, note = path.stem, ""
    if path.stat().st_size > 512 * 1024**2:
        raise ValueError("Input files are limited to 512 MiB.")
    with path.open("rb") as f:
        digest = file_digest(f, "sha256").hexdigest()
    if source.lower().endswith((".gz", ".tgz", ".tar")):
        try:
            return tuple(_dataset(path, digest, name, modes, note, member)
                         for member, name, modes, note in tar_tables(path, estimate_bonds=estimate_bonds,
                                                                    use_evec=use_evec))
        except (tarfile.ReadError, EOFError) as exc:
            raise ValueError("Expected an intact TAR archive with an ALAMODE or QE table.") from exc
    elif path.suffix.lower() == ".zip":
        modes = phonopy_modes(path)
        note = "Phonopy · Γ из готовых сил или констант."
    elif path.suffix.lower() in {".rref", ".vsref"}:
        from vibrational_finder.services.reference_card_io import read_reference_card
        doc = read_reference_card(path)
        name, modes = modes_from_card(doc)
    elif path.suffix.lower() in {".json", ".bands", ".dat"}:
        with path.open("rb") as f:
            raw = f.read(MAX_TEXT+1)
        if len(raw) > MAX_TEXT:
            raise ValueError("The table is too large.")
        if path.suffix.lower() == ".json":
            doc = json.loads(raw)
            name, modes = modes_from_card(doc) if doc.get("format") == "vibrational-reference" else mode_document(doc)
            provenance = doc.get("provenance", {})
            if isinstance(provenance, dict) and isinstance(provenance.get("summary"), str):
                note = provenance["summary"][:512]
        else:
            modes = harmonic_modes(raw) if path.suffix.lower() == ".bands" else qe_modes(raw)
    else:
        raise ValueError("Supported files include .rref, JSON, QE/ALAMODE archives and Phonopy ZIP files.")
    dataset = _dataset(path, digest, name, modes, note)
    if path.suffix.lower() in {".rref", ".vsref", ".json"} and doc.get("format") == "vibrational-reference":
        if (doc.get("metadata") or {}).get("profile") == "Lorentzian":
            dataset = replace(dataset, line_shape="Lorentzian")
    return (dataset,)


def _dataset(path, digest, name, modes, note, member=""):
    if len(modes) > 1000 or any(not isfinite(m.frequency) or abs(m.frequency) > 12000 for m in modes):
        raise ValueError("Invalid frequency set.")
    lowest = sorted(range(len(modes)), key=lambda i: abs(modes[i].frequency))[:3]
    phonons = path.suffix.lower() not in {".rref", ".vsref", ".json"}
    translation = set(lowest) if phonons and len(lowest) == 3 and all(abs(modes[i].frequency) < .1 for i in lowest) else set()
    optical = tuple(m for i, m in enumerate(modes) if i not in translation and m.frequency > 1e-6)
    if translation:
        note += " Три около-нулевые трансляционные моды исключены."
    if not optical:
        raise ValueError("No positive frequencies.")
    return Dataset(name[:120], path.name, digest, optical, note, member)
