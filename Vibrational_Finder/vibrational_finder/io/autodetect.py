from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from collections.abc import Sequence

from itertools import islice, pairwise
from math import isfinite

from vibrational_finder.core.axis_units import axis_unit
from vibrational_finder.core.models import SignalKind
from vibrational_finder.io.xy_table import text_xy_rows
from vibrational_finder.models import spectrum_kind


@dataclass(slots=True, frozen=True)
class SpectrumImportGuess:
    kind: SignalKind = SignalKind.UNKNOWN
    x_unit: str = "cm-1"
    y_unit: str = "a.u."
    peak_direction: str = "positive"
    x_reversed: bool = False
    confidence: float = 0.0
    warnings: tuple[str, ...] = field(default_factory=tuple)


def _read_text_sample(path: Path) -> str:
    if path.suffix.casefold() == ".xlsx":
        return ""
    try:
        with path.open(encoding="utf-8", errors="ignore") as stream:
            return stream.read(120_000)
    except OSError:
        return ""


def axis_header(text: str) -> str:
    """Prefer explicit coordinate declarations to names and laser metadata."""
    header = text.lower().replace("−", "-").replace("⁻¹", "-1")
    declared = re.search(r"(?m)^[# \t]*x\s*units\s*[:=]\s*([^\r\n$]+)", header)
    if declared:
        return axis_unit(declared[1].strip())
    for line in header.splitlines():
        field = re.split(r"[,;\t]", line.lstrip('\ufeff#; "'), maxsplit=1)[0].strip('" ')
        if re.match(r"(?:wavenumber_|x_|x\s*[([]?\s*)?(?:nm|ev)\b", field):
            return "nm" if "nm" in field else "eV"
        if re.match(r"(?:(?:scattered\s+)?wavelength|lambda|длина волны)\b", field):
            return "nm"
        if re.match(r"(?:energy|энергия)\b", field):
            return "eV"
        if re.match(r"(?:(?:raman[ _-]+)?shift|wave[ _-]?number|рамановский сдвиг|волновое число)\b", field):
            return "cm-1"
    return ""


def declared_spectrum_units(path: str | Path) -> tuple[str, str]:
    """Read declared axes for archival cards; do not turn a guess into metadata."""
    header = _read_text_sample(Path(path))[:20_000].lower().replace("−", "-").replace("⁻¹", "-1")
    x_unit = axis_header(header)
    y_unit = ""
    for pattern, unit in (
        (r"\bcounts\b", "counts"), (r"\ba\.?\s*u\.?\b|arbitrary units", "a.u."),
        (r"\babsorbance\b", "absorbance"), (r"%t\b|transmittance", "%T"),
    ):
        if re.search(r"(?:y\s*units\s*[:=]\s*|intensity\s*\(\s*)" + pattern, header):
            y_unit = unit
            break
    return x_unit, y_unit


def has_explicit_infrared_metadata(path: Path) -> bool:
    """Do not use the spectral range alone: Raman can extend above 1800 cm⁻¹."""
    header = _read_text_sample(path)[:20_000]
    return (
        path.suffix.casefold() == ".spa"
        or bool(re.search(r"(?<![\w])(?:ft[ _-]?ir|infrared|ir|atr)(?![^\W_])",
                          path.stem.replace("_", " "), re.I))
        or bool(re.search(r"\b(?:ft[ _-]?ir|infrared|ir spectrum|absorbance|transmittance)\b|%\s*t\b",
                          header, re.I))
    )


def _numeric_rows_from_text(text: str, *, max_rows: int = 4096) -> list[tuple[float, float]]:
    pairs = ((x, y) for _, x, y in text_xy_rows(text) if x is not None and y is not None)
    return list(islice(pairs, max_rows))


def _contains_any(text: str, tokens: Sequence[str]) -> bool:
    return any(token in text for token in tokens)


def _infer_x_unit(text: str, x_values: Sequence[float]) -> tuple[str, float]:
    explicit = axis_header(text)
    if explicit:
        return explicit, 1.0
    normalized = " ".join(line for line in text.lower().splitlines()
                          if not re.search(r"laser|excitation|лазер|возбужден", line))
    if _contains_any(normalized, ("raman shift", "raman_shift", "1/cm", "cm-1", "cm^-1", "wavenumber")):
        return "cm-1", 0.95
    if _contains_any(normalized, ("xunits=1/cm", "xunits=cm", "x units=1/cm")):
        return "cm-1", 0.95
    if _contains_any(normalized, ("wavelength", "lambda", "xunits=nm", "x units=nm", " nanometer", " nm")):
        return "nm", 0.8
    if _contains_any(normalized, ("xunits=ev", "x units=ev", "energy", " ev")):
        return "eV", 0.8
    finite = [v for v in x_values if isfinite(v)]
    if finite:
        x_min, x_max = min(finite), max(finite)
        if 0.0 <= x_min and x_max <= 20.0:
            return "eV", 0.55
    return "cm-1", 0.35


def _infer_y_unit_and_direction(text: str) -> tuple[str, str, float]:
    normalized = text.lower()
    if _contains_any(normalized, ("transmittance", "%t", "percent t", "transmission")):
        return "%T", "negative", 0.95
    if _contains_any(normalized, ("reflectance", "%r")):
        return "%R", "negative", 0.75
    if _contains_any(normalized, ("absorbance", "absorption")):
        return "absorbance", "positive", 0.9
    if _contains_any(normalized, ("intensity", "counts", "a.u.", "arbitrary")):
        return "a.u.", "positive", 0.55
    return "a.u.", "positive", 0.3


def _kind_scores(text: str, x_values: Sequence[float], y_unit: str, direction: str) -> dict[SignalKind, float]:
    normalized = text.lower()
    scores = {SignalKind.RAMAN: 0.0, SignalKind.FTIR: 0.0}
    if _contains_any(normalized, ("raman", "raman shift", "532", "633", "785", "488 nm", "514 nm")):
        scores[SignalKind.RAMAN] += 4.0
    if _contains_any(normalized, ("ftir", "infrared", "ir spectrum", "atr", "transmittance", "absorbance")):
        scores[SignalKind.FTIR] += 4.0
    if y_unit in {"%T", "%R"} or direction == "negative":
        scores[SignalKind.FTIR] += 2.0
    finite = [v for v in x_values if isfinite(v)]
    if finite:
        x_min, x_max = min(finite), max(finite)
        if 40.0 <= x_min <= 250.0 and 700.0 <= x_max <= 1800.0:
            scores[SignalKind.RAMAN] += 1.0
        if x_min <= 800.0 and x_max >= 1800.0:
            scores[SignalKind.FTIR] += 1.0
    return scores


def _x_reversed_from_rows(rows: list[tuple[float, float]], x_values: Sequence[float]) -> bool:
    axis = [row[0] for row in rows] if len(rows) >= 3 else x_values
    return sum((b < a) - (b > a) for a, b in pairwise(axis) if isfinite(b - a)) > 0


def guess_spectrum_metadata(
    path: str | Path,
    *,
    x: Sequence[float] | None = None,
    y: Sequence[float] | None = None,
    kind_hint: str | SignalKind | None = None,
    table_header: str | None = None,
) -> SpectrumImportGuess:
    source = Path(path)
    explicit_kind = spectrum_kind(kind_hint)
    raw_text = _read_text_sample(source) if table_header is None else table_header
    identity_text = " ".join([source.name, *source.parts[-4:], raw_text[:20_000]]).lower()
    rows = _numeric_rows_from_text(raw_text)
    x_values = list(map(float, x)) if x is not None else [row[0] for row in rows]
    y_values = map(float, y) if y is not None else (row[1] for row in rows)

    warnings: list[str] = []
    finite_x = [v for v in x_values if isfinite(v)]
    finite_y = [v for v in y_values if isfinite(v)]
    if len(finite_x) < 3 or len(finite_y) < 3:
        warnings.append("too few numeric x/y points")
    if len(set(finite_x)) < len(finite_x):
        warnings.append("duplicate x values")
    if finite_y and not any(finite_y):
        warnings.append("zero intensity")
    x_reversed = _x_reversed_from_rows(rows, x_values)
    if x_reversed:
        warnings.append("x axis appears reversed")

    x_unit, x_confidence = _infer_x_unit(raw_text[:20_000], x_values)
    y_unit, direction, y_confidence = _infer_y_unit_and_direction(identity_text)
    if re.search(r"(?:y\s*units\s*[:=]\s*|intensity\s*\(\s*)counts\b", raw_text, re.I):
        y_unit = "counts"
    scores = _kind_scores(identity_text, x_values, y_unit, direction)
    if explicit_kind != SignalKind.UNKNOWN:
        kind = explicit_kind
        kind_confidence = 1.0
    else:
        best_kind, best_score = max(scores.items(), key=lambda item: item[1])
        other_score = min(scores.values())
        if best_score <= 0.0 or best_score - other_score < 0.75:
            kind = SignalKind.UNKNOWN
            kind_confidence = 0.0
            warnings.append("spectrum type is ambiguous")
        else:
            kind = best_kind
            kind_confidence = min(0.95, 0.35 + 0.12 * (best_score - other_score))

    confidence = min(1.0, max(kind_confidence, 0.0) * 0.65 + x_confidence * 0.2 + y_confidence * 0.15)
    return SpectrumImportGuess(
        kind=kind,
        x_unit=x_unit,
        y_unit=y_unit,
        peak_direction=direction,
        x_reversed=x_reversed,
        confidence=float(confidence),
        warnings=tuple(dict.fromkeys(warnings)),
    )
