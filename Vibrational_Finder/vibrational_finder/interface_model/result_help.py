"""Explain saved matching evidence without changing the project or recomputing it."""
from textwrap import fill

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
    if data.combination:
        lines.extend(["", tr("Fixed phases") + " · " + " + ".join(data.combination[:-1]),
                      tr("One proposed addition") + " · " + data.combination[-1]])
    terms = dict(data.terms)
    if terms:
        lines.extend(["", tr("Calculation details")])
        for key, label in (("max_shift", "Maximum shift"), ("step", "Shift step"), ("tolerance", "Tolerance")):
            if key in terms:
                lines.append(tr(label) + f" · {terms[key]:g} {unit}")
        if "eligible" in terms:
            lines.append(tr("Eligible reference bands") + f" · {terms['eligible']:g}")
        if "profile" in terms:
            lines.append(tr("Band profile and reverse search factor") + f" · × {terms['profile']:.3f}")
            lines.append(tr("When available, relative heights and widths help check the reference bands. Extra peaks may belong to other phases."))
        if not gain and {"support", "dominant", "base"} <= terms.keys():
            lines.append(tr("One pair gives a factor of 0.25, two give 0.78 and three or more give 1. "
                            "Missing dominant bands can reduce the score further."))
            lines.append(f"{data.position:.3f} × {terms.get('profile', 1.):.3f} × {terms['support']:.3f} "
                         f"× {terms['dominant']:.3f} ≈ {terms['base']:.3f}")
        if "base" in terms:
            before = terms.get("before_joint", data.score)
            lines.append(tr("Priority adjustment") + f" · {before-terms['base']:+.3f}")
        if "joint_reduction" in terms:
            lines.append(tr("Reduction in squared profile residual") + f" · {terms['joint_reduction']:.1%}")
            lines.append(tr("Profile shift") + f" · {terms['joint_shift']:+.2f} {unit}")
            lines.append(tr("NNLS score adjustment") + f" · {data.score-terms['before_joint']:+.3f}")
            lines.append(tr("Each row tests one addition to the same fixed phases. The reduction is not a phase fraction."))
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


def laser_tip(value):
    if value is None:
        return ""
    return tr("Excitation wavelength used to record the reference spectrum") + f" · {value:g} " + tr("nm")


def score_tip(row, column):
    """Explain a displayed cell from the same immutable snapshot as the table."""
    accepted = len(row.cells) == 3
    if accepted:
        if column != 2 or row.cells[2] is None:
            return ""
        score = row.cells[2]
        mode = row.selection_origin or "Saved score"
        gain = mode == "Gain"
    else:
        if column == 3:
            return laser_tip(row.cells[3])
        if column not in (4, 5):
            return ""
        gain = column == 5
        if gain and row.cells[5] is None:
            return tr("Gain compares a new candidate with the bands left after accepting a phase.")
        if not gain and row.cells[4] is None:
            return tr("Match evaluates the first phase. Use Gain to compare additions to the accepted phases.")
        score = row.gain_score if gain else row.cells[4]
        mode = "Gain" if gain else "Match"

    data = row.evidence
    if not data or (not data.total and not data.terms):
        return tr("No saved comparison for this row. A library preview alone does not calculate Match.")
    lines = []
    if not gain and data.ranker and not accepted:
        lines.extend([f"{tr('Model rank')} · {score:g} · {data.ranker}",
                      tr("Plugin rank is in model units. Standard Match is shown separately.")])
        mode, score = "Standard Match", data.score
    lines.append(f"{tr(mode)} · {score:.1f}")
    if gain and not accepted:
        # Ranked Gain counts only pairs in the saved residual, not every pair in the fit.
        counts = row.cells[5].partition("·")[0].strip()
        lines.append(counts + " · " + tr("Matched bands / remaining bands after accounting for accepted phases"))
    elif data.total:
        label = "Paired bands" if accepted else "Matched bands / observed bands"
        lines.append(f"{data.matched} / {data.total} · " + tr(label))
    lines.append(tr("Reference shift") + f" · {data.shift:+.2f} {tr('cm⁻¹')}")
    terms = dict(data.terms)
    before = terms.get("before_joint", data.score)
    if {"support", "dominant", "profile", "base"} <= terms.keys():
        lines.append(tr("Position score × profile × pair support × dominant band factor"))
        lines.append(f"{data.position:.2f} × {terms['profile']:.3f} × {terms['support']:.3f} × "
                     f"{terms['dominant']:.3f} ≈ {terms['base']:.2f}")
    elif {"wp", "wi", "wr", "wc", "intensity", "correlation"} <= terms.keys():
        lines.append(tr("Weighted score"))
        for label, key, value in (("Position", "wp", data.position), ("Intensity", "wi", terms["intensity"]),
                                  ("Correlation", "wr", terms["correlation"]), ("Coverage", "wc", data.coverage)):
            if terms[key]:
                lines.append(f"{tr(label)} · {terms[key]:.0%} × {value:.2f}")
    elif "base" in terms:
        lines.append(tr("Band comparison score") + f" · {terms['base']:.2f}")
    else:
        lines.append(tr("These are stored values. The exact weights and all intermediate steps are not recorded."))
    if "base" in terms and abs(before - terms["base"]) >= .005:
        lines.append(tr("Priority adjustment") + f" · {before-terms['base']:+.2f}")
    if "joint_reduction" in terms:
        lines.append(tr("Reduction in squared profile residual") + f" · {terms['joint_reduction']:.1%}")
        lines.append(tr("NNLS score adjustment") + f" · {data.score-before:+.2f}")
    if gain and "gain_order" in terms:
        lines.append(tr("Ranking also checks the residual profile. The order can differ from the Gain score."))
    lines.append(tr("The score measures agreement. It does not give a phase fraction or a probability."))
    return "\n".join(fill(line, width=64, break_long_words=False) for line in lines)
