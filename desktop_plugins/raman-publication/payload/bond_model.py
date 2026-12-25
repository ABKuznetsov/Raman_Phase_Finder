"""Relative bond-polarizability estimate from published Γ eigenvectors only."""
from dataclasses import replace
from itertools import product
from math import dist, isfinite, sqrt
import re
from xml.etree import ElementTree


BOHR = .529177210903
SHELL = 1.12
MODEL = "bond-polarizability-r3-v1"


def _triple(line):
    a, b, c = map(float, line.split()[:3])
    if not all(isfinite(x) and abs(x) < 1e5 for x in (a, b, c)):
        raise ValueError("Invalid coordinates.")
    return a, b, c


def _dot(a, b):
    return sum(x*y for x, y in zip(a, b))


def _vector(frac, lattice):
    a, b, c = frac
    return tuple(a*x + b*y + c*z for x, y, z in zip(*lattice))


def _dual(cell):
    rows = []
    for i in range(3):
        x, y, z = cell[i-2]
        a, b, c = cell[i-1]
        v = (y*c-z*b, z*a-x*c, x*b-y*a)
        volume = _dot(v, cell[i])
        if abs(volume) < 1e-6:
            raise ValueError("Singular primitive cell.")
        rows.append(tuple(t/volume for t in v))
    return rows


def _structure(poscar, header, evec, count):
    """Check cell, species and atom order. Read only the XML structure and mapping."""
    lines = poscar.decode("utf8").splitlines()
    scale = float(lines[1])
    if not 0 < scale < 1e4 or not lines[7].strip().lower().startswith("d"):
        raise ValueError("Expected direct POSCAR coordinates.")
    cell = [tuple(x*scale for x in _triple(row)) for row in lines[2:5]]
    for a, b in zip(cell, evec[1:4], strict=True):
        if dist(a, [x*BOHR for x in _triple(b)]) > 1e-4:
            raise ValueError("Mismatched eigenvector cell.")
    dual = _dual(cell)
    names = lines[5].split()
    numbers = list(map(int, lines[6].split()))
    if (sum(numbers) != count or min(numbers) <= 0 or len(names) != len(numbers)
            or not all(re.fullmatch(r"[A-Z][a-z]?", name) for name in names)):
        raise ValueError("Mismatched atom count.")
    coords = [_triple(row) for row in lines[8:8+count]]
    masses = next(line for line in evec[:32] if line.startswith("# Atomic masses"))
    weights = list(map(float, masses.split(":")[1].split()))
    if len(weights) != len(names) or not all(0.1 < x < 500 for x in weights):
        raise ValueError("Missing or invalid masses.")
    atoms = [(name, mass) for name, n, mass in zip(names, numbers, weights) for _ in range(n)]
    end = b"</Symmetry>"
    if end not in header or b"<!" in header or b"\0" in header:
        raise ValueError("Invalid ALAMODE header.")
    root = ElementTree.fromstring(header.split(end, 1)[0] + end + b"</Data>")
    symbols = [el.text.strip() for el in root.findall("Structure/AtomicElements/element")]
    if symbols != names:
        raise ValueError("Mass order differs from POSCAR.")
    supercell = [_triple(row.text) for row in root.findall("Structure/LatticeVector/*")]
    sites = {int(row.get("index")): row for row in root.findall("Structure/Position/pos")}
    mapping = {int(row.get("atom")): int(row.text)
               for row in root.findall("Symmetry/Translations/map[@tran='1']")}
    if len(mapping) != count or len(supercell) != 3:
        raise ValueError("Missing primitive mapping.")
    for index, (frac, (symbol, _)) in enumerate(zip(coords, atoms, strict=True), 1):
        node = sites[mapping[index]]
        xyz = _vector(_triple(node.text), supercell)
        diff = [BOHR*_dot(xyz, row)-x for row, x in zip(dual, frac)]
        if node.get("element") != symbol or any(abs(x-round(x)) > 1e-4 for x in diff):
            raise ValueError("Inconsistent primitive coordinates.")
    return cell, [tuple(x % 1 for x in row) for row in coords], [m for _, m in atoms], [s for s, _ in atoms]


def _contacts(cell, positions):
    """Union of geometric nearest-neighbour shells. Each periodic pair counts once."""
    shifts = [_vector(t, cell) for t in product((-1, 0, 1), repeat=3)]
    xyz = [_vector(x, cell) for x in positions]
    nearest = [float("inf")]*len(xyz)
    pairs = []
    for i, first in enumerate(xyz):
        for j in range(i+1, len(xyz)):
            diff = tuple(a-b for a, b in zip(xyz[j], first))
            for offset in shifts:
                v = tuple(a+b for a, b in zip(diff, offset))
                r = sqrt(_dot(v, v))
                if r < .1:
                    raise ValueError("Overlapping sites.")
                if r <= SHELL*max(nearest[i], nearest[j]):
                    pairs.append((i, j, r, v))
                nearest[i] = min(r, nearest[i])
                nearest[j] = min(r, nearest[j])
    # A missing image would differ by at least one full fractional coordinate.
    # Avoid incomplete shells for very skew cells.
    if max(nearest)*SHELL*max(sqrt(_dot(row, row)) for row in _dual(cell)) >= 1:
        raise ValueError("Geometric shell is not resolved.")
    return [(i, j, r, tuple(x/r for x in v)) for i, j, r, v in pairs
            if r <= SHELL*max(nearest[i], nearest[j])]


def _tensor(contacts, motion):
    # Directional derivative of (I + n nᵀ)/r³. The unknown overall scale cancels.
    tensor = [[0.]*3 for _ in range(3)]
    for i, j, r, n in contacts:
        delta = [motion[3*j+k] - motion[3*i+k] for k in range(3)]
        dr = _dot(delta, n)
        for a in range(3):
            for b in range(a, 3):
                tensor[a][b] += (n[a]*delta[b] + delta[a]*n[b]
                                 - dr*(3*(a == b) + 5*n[a]*n[b])) / r**4
                tensor[b][a] = tensor[a][b]
    return tuple(map(tuple, tensor))


def estimate(modes, vectors, header_lines, poscar, header, space_group=0, estimate_bonds=True):
    from .mode_character import symmetries, characterize
    if not poscar or not header or not 6 <= len(modes) <= 540:
        return modes
    try:
        cell, positions, masses, symbols = _structure(poscar, header, header_lines, len(modes)//3)
        bonds = _contacts(cell, positions)
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, StopIteration, ElementTree.ParseError):
        return modes
    result = []
    sym = symmetries(space_group, cell, positions, symbols, vectors)
    assignments = characterize(masses, symbols, bonds, vectors, modes, sym)
    for mode, vector, ir, (code, atoms, weights) in zip(modes, vectors, sym, assignments, strict=True):
        mode = replace(mode, symmetry=ir, code=code, atoms=atoms, participation=weights)
        if not estimate_bonds:
            result.append(mode)
            continue
        # A global phase need not be real. |e_s R e_i|² adds real and imaginary parts.
        group = []
        for part in zip(*vector):
            if group and not any(part):
                continue
            motion = [x/sqrt(masses[k//3]) for k, x in enumerate(part)]
            inactive = ir == "A₂" or ir == "A₂g" or ir.endswith("u")
            group.append(((0.,)*3,)*3 if inactive else _tensor(bonds, motion))
        result.append(replace(mode, tensors=tuple(group), model=True))
    return result
