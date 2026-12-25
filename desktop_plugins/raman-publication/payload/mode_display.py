"""Shared mode identifiers, quantitative table and uncluttered curve annotations."""
from bisect import bisect_left
from vibrational_finder.plugin_api.ui import PlotLabel, PlotRowPoint

COLUMNS = ("cm⁻¹", "Sym.", "Mode ID", "Dir.", "Motion character", "S, %")
FULL = {
    "T": ("Sublattice translation", "Трансляция подрешёток"),
    "L": ("Libration", "Либрация"),
    "ν₁": ("Symmetric stretching", "Симметричное растяжение"),
    "ν₂": ("Symmetric bending", "Симметричная деформация"),
    "ν₃": ("Asymmetric stretching", "Асимметричное растяжение"),
    "ν₄": ("Asymmetric bending", "Асимметричная деформация"),
    "ν": ("Bond length change", "Изменение длины связи"),
    "⊥": ("Transverse motion", "Поперечное движение"),
}


def _clean(s):
    return "".join(c if c.isprintable() else " " for c in s).strip()[:128]


def mode_name(m):
    return _clean(" ".join(filter(None, (m.symmetry, m.code))) or m.label)


def assignment(mode, ru):
    desc = _motion(mode, ru)
    parts = [] if desc == "—" else [desc]
    if mode.atoms and mode.atoms not in desc:
        parts.append(_clean(mode.atoms))
    return " ".join(parts)[:128]


def mode_label(mode, height):
    return PlotLabel(mode.frequency, height, mode_name(mode), mode=True,
                     assignment=assignment(mode, False), assignment_ru=assignment(mode, True))


def low_area_rows(areas):
    maximum = max((a or 0. for _, a in areas), default=0.)
    return tuple(i for i, (_, area) in enumerate(areas)
                 if area is not None and (not maximum or area < maximum / 100))


def _motion(mode, ru):
    if mode.vibration:
        # Legacy projects stored just the axes in this field.
        if not (mode.label.startswith("Γ ") and set(mode.vibration) <= set("XYZ")):
            return _clean(mode.vibration)
    terms = FULL
    keys = mode.code.translate(str.maketrans("1234", "₁₂₃₄")).split("+")
    if all(k in terms for k in keys):
        return " + ".join(terms[k][ru] for k in keys)[:128]
    return "—"


def table_data(areas, ru):
    maximum = max((a or 0. for _, a in areas), default=0.)
    rows, details = [], []
    for mode, area in areas:
        label = mode_name(mode)
        axes = mode.direction
        if not axes and mode.label.startswith("Γ ") and set(mode.vibration) <= set("XYZ"):
            axes = mode.vibration
        ratio = (100 * (area/maximum)) if maximum and area else 0.
        percent = "—" if area is None else str(int(ratio + .5))
        code = mode.code or (mode.label if not mode.symmetry else "")
        rows.append((str(int(mode.frequency + .5)), _clean(mode.symmetry) or "—", _clean(code) or "—",
                     _clean(axes) or "—", assignment(mode, ru) or "—", percent))
        parts = [label, assignment(mode, ru), axes]
        if mode.label != label:
            parts.append(mode.label)
        if mode.participation:
            parts.append(("Вклад по массам " if ru else "Mass participation ") + mode.participation)
        if area is not None:
            parts.append(f"S = {percent}%")
        details.append(" · ".join(_clean(s) for s in parts if s and s != "—")[:512])
    return tuple(rows), tuple(details)


def row_points(areas, x, points, labels):
    """Keep exact source positions and interpolate only the displayed profile height."""
    captions = {label.x: i for i, label in enumerate(labels)}
    for mode, _ in areas:
        f = mode.frequency
        height = None
        if x and x[0] <= f <= x[-1]:
            i = max(1, bisect_left(x, f))
            u, a = points[i-1]
            v, b = points[i]
            height = a + (b-a) * ((f-u)/(v-u))
        yield PlotRowPoint(f, height, captions.get(f))


def annotations(areas, x, y, low, scale, view):
    """Anchor a label to the unshifted frequency. Prefer stronger lines in crowded regions."""
    left, right = view
    span = right-left
    peak = max(y, default=0.)
    if span <= 0 or peak <= 0:
        return ()
    placed, labels = [], []
    for mode, area in sorted(areas, key=lambda pair: pair[1] or 0., reverse=True):
        name = mode_name(mode)
        if not area or not name or not left <= mode.frequency <= right:
            continue
        i = min(len(x)-1, bisect_left(x, mode.frequency))
        h = max(y[i], y[max(0, i-1)])/peak
        if h < .012:
            continue
        u = (mode.frequency-left)/span
        width = max(.04, .009*len(name))
        if any(abs(u-a) < .008 for a, _, _ in placed):
            continue
        height = h + .008
        nearby = [v for a, v, b in placed if abs(u-a) < (b+width)/2]
        if any(abs(height-v) < .075 for v in nearby):
            height = max(v for v in nearby if abs(height-v) < .075) + .08
            if height > min(1.02, h+.165) or any(abs(height-v) < .075 for v in nearby):
                continue
        placed.append((u, height, width))
        labels.append(mode_label(mode, low + height*peak*scale))
        if len(labels) >= 24:
            break
    return tuple(labels)
