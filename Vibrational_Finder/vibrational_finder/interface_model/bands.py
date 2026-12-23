"""Band editor columns and the selected band's read-only detail projection."""

from math import inf, isfinite

from vibrational_finder.interface_model.language import tr
from vibrational_finder.plugin_api.background import SpectrumView
from vibrational_finder.plugin_api.plot_bands import BandCardView

BAND_COLUMNS = (
    ("Position", "position", True),
    ("Intensity", "intensity", True),
    ("Width", "width", True),
    ("Prominence", "prominence", True),
    ("Mode", "mode", False),
    ("Assignment", "assignment", False),
    ("Symmetry", "symmetry", False),
    ("Polarization", "polarization", False),
    ("Orientation", "orientation", False),
    ("Comment", "source_comment", False),
    ("Confidence", "confidence", True),
)
BAND_FIELDS = {key: numeric for _, key, numeric in BAND_COLUMNS}
BAND_CARD_FIELDS = (
    ("position", "Position"),
    ("local_intensity", "Local intensity"),
    ("width", "Width"),
    ("prominence", "Prominence"),
    ("residual", "Residual"),
    ("mode", "Mode"),
    ("assignment", "Assignment"),
    ("confidence", "Confidence"),
)
BAND_PROFILE_COLOR = "#d81b60"


def band_cell(value):
    return (type(value) is list and len(value) == 3 and type(value[0]) is int and value[0] >= 0
            and type(value[1]) is str and value[1] in BAND_FIELDS and type(value[2]) is str)


def nearest_band_sample(spectrum, position):
    """Return the nearest usable sample index to a position within the trace."""
    xs, ys = spectrum.x, spectrum.y
    if not isfinite(position) or len(xs) != len(ys):
        return None
    low, high, distance = inf, -inf, inf
    nearest = None
    for index, (x, y) in enumerate(zip(xs, ys)):
        if not (isfinite(x) and isfinite(y)):
            continue
        low, high = min(low, x), max(high, x)
        delta = abs(x - position)
        if nearest is None or delta < distance:
            nearest, distance = index, delta
    return nearest if low <= position <= high else None


def _local_profile(spectrum, position):
    nearest = nearest_band_sample(spectrum, position)
    if nearest is None:
        return None, None
    xs, ys = spectrum.x, spectrum.y
    start, stop = max(0, nearest - 2), min(len(xs), nearest + 3)
    points = tuple((x, y) for x, y in zip(xs[start:stop], ys[start:stop]) if isfinite(x) and isfinite(y))
    x, y = zip(*points)
    return SpectrumView(x, y, spectrum.x_unit, spectrum.y_unit), float(ys[nearest])


def project_band_card(spectrum, band, target) -> BandCardView:
    profile, local_intensity = _local_profile(spectrum, band.position)
    residual = float(band.intensity) - local_intensity if local_intensity is not None else None
    return BandCardView(
        target, float(band.position), spectrum.x_unit, float(band.width), float(band.prominence),
        band.mode, band.symmetry, band.assignment, float(band.confidence), local_intensity, residual, profile,
    )


def band_card_values(card: BandCardView) -> dict[str, str]:
    def number(value):
        return f"{value:.6g}" if value is not None else tr("Unavailable")

    return {
        "position": f"{card.position:.6g} {card.x_unit or 'cm-1'}",
        "local_intensity": number(card.local_intensity),
        "width": number(card.width),
        "prominence": number(card.prominence),
        "residual": number(card.residual),
        "mode": " · ".join(dict.fromkeys(value for value in (card.mode, card.symmetry) if value)) or "—",
        "assignment": card.assignment or "—",
        "confidence": number(card.confidence),
    }


def band_profile_ranges(profile: SpectrumView):
    def padded(values):
        low, high = min(values), max(values)
        padding = (high - low or max(abs(low), 1.)) * .08
        return low - padding, high + padding

    return padded(profile.x), padded(profile.y)
