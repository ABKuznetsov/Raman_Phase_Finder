"""Explain saved matching evidence without changing the project or recomputing it."""
from .language import tr
from .learning import article


def result_pages(row, sample, *, selected=False):
    title = tr("How was this result obtained?")
    data = row.evidence if row else None
    if data is None or not data.total:
        reason = ("No saved comparison for this row. A library preview alone does not calculate Match."
                  if selected or row else "Select a candidate after phase identification.")
        return title, [(tr("Result"), tr(reason)), ("Match", article("score")[1]), ("Gain", article("gain")[1])]

    source, formula, name, laser, score, gain = row.cells
    mode = "Gain" if gain else "Match"
    lines = [tr("Sample") + " · " + (sample or "—"), f"{source} · {data.entry}",
             " · ".join(filter(None, (name, formula)))]
    if laser is not None:
        lines.append(tr("Reference laser") + f" · {laser:g} " + tr("nm"))
    if data.ranker and score is not None:
        lines.extend([tr("Model rank") + f" · {score:g} · {data.ranker}",
                      tr("Plugin rank is in model units. Standard Match is shown separately.")])
    if not gain and score is None:
        lines.append(tr("Gain is not available for this row. The original comparison is shown below."))
    unit = tr("cm⁻¹")
    lines.extend(["", f"{mode} · {data.score:.2f}", tr("Paired bands") + f" · {data.matched} / {data.total}",
                  tr("Coverage") + f" · {data.coverage:.2f}%",
                  tr("Position score") + f" · {data.position:.2f}",
                  tr("Reference shift") + f" · {data.shift:+.2f} {unit}"])
    terms = dict(data.terms)
    if terms:
        lines.extend(["", tr("Calculation details")])
        for key, label in (("max_shift", "Maximum shift"), ("step", "Shift step"), ("tolerance", "Tolerance")):
            if key in terms:
                lines.append(tr(label) + f" · {terms[key]:g} {unit}")
        if "eligible" in terms:
            lines.append(tr("Eligible reference bands") + f" · {terms['eligible']:g}")
        if not gain and {"support", "dominant", "base"} <= terms.keys():
            lines.extend([tr("Position score × pair support × dominant band factor"),
                          f"{data.position:.3f} × {terms['support']:.3f} × {terms['dominant']:.3f} ≈ {terms['base']:.3f}",
                          tr("One pair gives a factor of 0.25, two give 0.78 and three or more give 1. "
                             "Missing dominant bands can reduce the score further.")])
        if "base" in terms:
            lines.append(tr("Priority adjustment") + f" · {data.score-terms['base']:+.3f}")
        if {"wp", "wi", "wr", "wc", "intensity", "correlation"} <= terms.keys():
            lines.extend([tr("Weighted score"), *(
                tr(name) + f" · {terms[key]:g} × {val:.3f}" for name, key, val in (
                    ("Position", "wp", data.position), ("Intensity", "wi", terms["intensity"]),
                    ("Correlation", "wr", terms["correlation"]), ("Coverage", "wc", data.coverage)))])
    if gain:
        priority = {"off": "Off", "intensity": "Intensity", "position": "Position"}.get(data.priority)
        if priority:
            lines.append(tr("Peak priority") + " · " + tr(priority))
        if data.measured:
            lines.append(tr("Measured range") + " · %.2f – %.2f " % data.measured + unit)
        if data.masked:
            lines.append(tr("Excluded intervals") + " · " + ", ".join("%.2f–%.2f" % p for p in data.masked) + " " + unit)
    lines.extend(["", tr("Gain uses the bands left after accepting phases. The algorithm pairs each band at most once, "
                         "rewards small differences, accounts for coverage on both sides and penalizes large shifts."
                         if gain else "Match compares the measured spectrum with a reference. A high score is a reason "
                         "to inspect the pairs, not a probability or a concentration.")])
    if not terms:
        lines.append(tr("These are stored values. The exact weights and all intermediate steps are not recorded."))
    if data.matched == 1:
        lines.append(tr("Only one pair supports this result. Check other bands before assigning the phase."))
    lines.extend(["", tr("Measured → reference + shift · difference (cm⁻¹)")])
    if data.pairs is None:
        lines.append(tr("No band pairs were saved."))
    elif not data.pairs:
        lines.append(tr("No paired bands."))
    else:
        for index, observed in data.pairs:
            if 0 <= index < len(row.markers):
                ref = row.markers[index]
                lines.append(f"{observed:.2f} → {ref:.2f} {data.shift:+.2f} · Δ {observed-ref-data.shift:+.2f}")
            else:
                lines.append(f"{observed:.2f} → —")
    if data.unassigned:
        lines.extend(["", tr("Unassigned bands (cm⁻¹)"), ", ".join(f"{p:.2f}" for p in data.unassigned)])
    return title, [(tr("Result"), "\n".join(lines)), ("Match", article("score")[1]), ("Gain", article("gain")[1])]
