"""Assign Γ motion from supplied mass-weighted vectors, without solving for phonons."""
from collections import defaultdict
from itertools import combinations
from math import sqrt

from .bond_model import _dot, _dual, _vector


def _operation(cell, xyz, symbols, transform):
    # Check the axes of the supplied lattice, then find the fractional translation
    # (including the glide or screw). Its Bloch phase is one at Γ.
    dual = _dual(cell)
    def mapped(row):
        return tuple(_dot(transform(*row), axis) for axis in dual)

    def equivalent(a, b):
        return all(abs(x-y-round(x-y)) < 1e-4 for x, y in zip(a, b))

    if not all(equivalent(mapped(row), (0, 0, 0)) for row in cell):
        return None
    positions = [mapped(_vector(p, cell)) for p in xyz]
    candidates = defaultdict(list)
    for i, symbol in enumerate(symbols):
        candidates[symbol].append(i)
    anchor = min(range(len(xyz)), key=lambda k: len(candidates[symbols[k]]))
    for target in candidates[symbols[anchor]]:
        delta = [x-y for x, y in zip(xyz[target], positions[anchor])]
        perm = []
        for symbol, row in zip(symbols, positions):
            shifted = [x+y for x, y in zip(row, delta)]
            dest = next((i for i in candidates[symbol] if equivalent(shifted, xyz[i])), None)
            if dest is None:
                break
            perm.append(dest)
        if len(set(perm)) == len(xyz):
            return perm, transform
    return None


def _overlap(op, vector):
    perm, transform = op
    return sum(_dot(transform(*part[3*i:3*i+3]), part[3*j:3*j+3])
               for part in zip(*vector) for i, j in enumerate(perm))


def symmetries(group, cell, xyz, symbols, vectors):
    """Character tests for verified C3v, C4h and D3d operations in the archive frame."""
    c3 = lambda x, y, z: (-(x+sqrt(3)*y)/2, (sqrt(3)*x-y)/2, z)
    mirror = lambda x, y, z: (-x, y, z)
    inv = lambda x, y, z: (-x, -y, -z)
    c4 = lambda x, y, z: (-y, x, z)
    c2 = lambda x, y, z: (-x, -y, z)
    transforms = {161: (c3, mirror), 88: (c4, c2, inv), 166: (c3, mirror, inv)}
    ops = [_operation(cell, xyz, symbols, fn) for fn in transforms.get(group, ())]
    if not ops or not all(ops):
        return [""] * len(vectors)

    def identify(vector):
        a, b, *parity = (_overlap(op, vector) for op in ops)
        if parity and abs(parity[0]) < .995:
            return ""
        suffix = ("g" if parity[0] > 0 else "u") if parity else ""
        if group == 88:
            if b < -.995:
                return "E" + suffix
            if b > .995 and abs(a) > .995:
                return ("A" if a > 0 else "B") + suffix
        elif abs(a + .5) < .005:
            return "E" + suffix
        elif a > .995 and abs(b) > .995:
            # For D3d the twofold generator is inversion times the vertical mirror.
            sign = b * (parity[0] if parity else 1)
            return ("A₁" if sign > 0 else "A₂") + suffix
        return ""
    return [identify(v) for v in vectors]


def _tetrahedra(bonds, symbols, masses):
    neighbors = defaultdict(list)
    for i, j, r, n in bonds:
        neighbors[i].append((j, r, n))
        neighbors[j].append((i, r, tuple(-x for x in n)))
    groups = []
    used = set()
    for c, links in neighbors.items():
        if len(links) != 4 or len({i for i, _, _ in links}) != 4:
            continue
        if symbols[c] == "O" or any(symbols[i] != "O" for i, _, _ in links):
            continue
        # Reject planar coordination and linked tetrahedra (shared oxygen).
        if any(not -.65 < _dot(p[2], q[2]) < -.08 for p, q in combinations(links, 2)):
            continue
        ids = [c] + [i for i, _, _ in links]
        if used.intersection(ids):
            return []
        used.update(ids)
        groups.append((ids, _basis(links, [sqrt(masses[i]) for i in ids])))
    return groups


def _basis(links, roots):
    # Orthogonal partition of 15 mass-weighted components: 3 translations, 3
    # rotations, 1 + 3 stretches, 2 symmetric bends and 3 remaining bends.
    basis = []
    def add(key, vec):
        for _, u in basis:
            proj = _dot(u, vec)
            vec = [x-proj*y for x, y in zip(vec, u)]
        length = sqrt(_dot(vec, vec))
        if length > 1e-9:
            basis.append((key, [t/length for t in vec]))

    coords = [(0.,)*3] + [tuple(r*x for x in n) for _, r, n in links]
    for k in range(3):
        add("T", [m*(j == k) for m in roots for j in range(3)])
    for k in range(3):
        add("L", [m*((k == (j+1)%3)*v[(j+2)%3] - (k == (j+2)%3)*v[(j+1)%3])
                  for m, v in zip(roots, coords) for j in range(3)])

    def gradient(i, j, direction):
        return [v*((k == j)-(k == i))/m for k, m in enumerate(roots) for v in direction]
    stretches = [gradient(0, j, n) for j, (_, _, n) in enumerate(links, 1)]
    add("ν₁", list(map(sum, zip(*stretches))))
    for row in stretches:
        add("ν₃", row)
    edges = [gradient(i, j, [b-a for a, b in zip(coords[i], coords[j])])
             for i, j in combinations(range(1, 5), 2)]
    for k in range(2):
        add("ν₂", [a+b-c-d for a, b, c, d in zip(edges[k], edges[5-k], edges[2], edges[3])])
    return basis


def characterize(masses, symbols, bonds, vectors, modes, sym):
    groups = _tetrahedra(bonds, symbols, masses)
    block = "/".join(sorted({symbols[ids[0]]+"O₄" for ids, _ in groups}))
    scores, weights = [], []
    for vector in vectors:
        score, share = defaultdict(float), defaultdict(float)
        for part in zip(*vector):
            if not any(part):
                continue
            for i, v in enumerate(part):
                share[symbols[i//3]] += v*v
            if groups:
                rest = _dot(part, part)
                for ids, basis in groups:
                    vec = [part[3*i+j] for i in ids for j in range(3)]
                    norm = _dot(vec, vec)
                    rest -= norm
                    for key, axis in basis:
                        component = _dot(axis, vec)**2
                        score[(key, block)] += component
                        norm -= component
                    score[("ν₄", block)] += max(0., norm)
                score[("T", block)] += max(0., rest)
            else:
                displacement = [t/sqrt(masses[k//3]) for k, t in enumerate(part)]
                for i, j, _, n in bonds:
                    diff = [displacement[3*j+k]-displacement[3*i+k] for k in range(3)]
                    stretch = _dot(n, diff)**2
                    pair = "–".join(sorted((symbols[i], symbols[j]), key=lambda s: (s == "O", s)))
                    score[("ν", pair)] += stretch
                    score[("⊥", pair)] += max(0., _dot(diff, diff)-stretch)
        scores.append(score)
        weights.append(share)

    for i, mode in enumerate(modes):
        # The basis in a degenerate subspace is arbitrary. Pool the assignment,
        # retaining each source vector's own Γ index, direction and area.
        partners = [i]
        if sym[i].startswith("E"):
            partners = [j for j in range(len(modes)) if sym[i] == sym[j]
                        and abs(modes[j].frequency-mode.frequency) < .001]
        pooled, elements = defaultdict(float), defaultdict(float)
        for j in partners:
            for k, v in scores[j].items():
                pooled[k] += v
            for k, v in weights[j].items():
                elements[k] += v / len(partners)
        ranked = sorted(pooled, key=pooled.get, reverse=True)
        if not ranked or pooled[ranked[0]] < 1e-12:
            yield "", "", ""
            continue
        code, atoms = ranked[0]
        if groups and len(ranked) > 1 and pooled[ranked[1]] >= .25*len(partners):
            code += "+" + ranked[1][0]
        shares = [f"{k} {v:.1%}" for k, v in sorted(elements.items(), key=lambda p:-p[1]) if v > .001]
        if code == "T":
            atoms = " ".join(k for k in sorted(elements, key=elements.get, reverse=True) if elements[k] >= .01)
        yield code, atoms[:128], ", ".join(shares)[:128]
