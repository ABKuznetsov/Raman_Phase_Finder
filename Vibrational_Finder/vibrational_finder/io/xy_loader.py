from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from importlib.util import find_spec
import posixpath
import re
import zipfile
import xml.etree.ElementTree as ET

from math import isclose, isfinite

from vibrational_finder.core.models import SignalKind
from vibrational_finder.io.autodetect import axis_header, guess_spectrum_metadata, has_explicit_infrared_metadata
from vibrational_finder.io.xy_table import XYRow, numeric_value, text_xy_rows
from vibrational_finder.models import ObservedSpectrum, ReferenceSpectrum, spectrum_kind


TEXT_SPECTRUM_SUFFIXES = {".txt", ".xy", ".csv", ".tsv", ".dat", ".asc", ".ascii", ".prn", ".dpt", ".txtr"}
JCAMP_SUFFIXES = {".jdx", ".dx"}
SPREADSHEET_SUFFIXES = {".xlsx"}
OPTIONAL_RAMANCHADA_SUFFIXES = {".spc", ".sp", ".spa", ".0", ".1", ".2", ".wdf", ".ngs", ".rruf", ".spe", ".cha"}


def supported_spectrum_extensions() -> tuple[str, ...]:
    return tuple(sorted(TEXT_SPECTRUM_SUFFIXES | JCAMP_SUFFIXES | SPREADSHEET_SUFFIXES | OPTIONAL_RAMANCHADA_SUFFIXES))


def ramanchada2_available() -> bool:
    try:
        return find_spec("ramanchada2") is not None
    except (ImportError, ValueError):
        return False


def _clean_xy(x_values, y_values) -> tuple[list[float], list[float]]:
    totals = {}
    counts = {}
    for x, y in zip(x_values, y_values, strict=True):
        if isfinite(x) and isfinite(y):
            totals[x] = totals.get(x, 0.) + y
            counts[x] = counts.get(x, 0) + 1
    axis = sorted(totals)
    return axis, [totals[x] / counts[x] for x in axis]


def _read_table(
    source: Path, rows: Iterable[XYRow], on_warning: Callable[[str], None] | None,
) -> tuple[list[float], list[float]]:
    xs, ys = [], []
    skipped = []
    for number, x, y in rows:
        if x is not None and y is not None:
            xs.append(x)
            ys.append(y)
        elif len(skipped) < 6 and (x is not None or y is not None):
            skipped.append(number)
    if not xs:
        # A recognized but incomplete table must not be reinterpreted by a fallback reader.
        if not skipped and source.suffix.lower() in TEXT_SPECTRUM_SUFFIXES and ramanchada2_available():
            return _read_ramanchada2(source)
        raise ValueError(f"No numeric x/y data found in {source}")
    if skipped and on_warning is not None:
        numbers = ", ".join(map(str, skipped[:5])) + (", …" if len(skipped) > 5 else "")
        on_warning(f"Skipped rows with missing or invalid X/Y values: {numbers}")
    return _clean_xy(xs, ys)


def _read_xy_text(
    path: str | Path, *, on_warning: Callable[[str], None] | None = None,
) -> tuple[list[float], list[float]]:
    source = Path(path)
    text = source.read_text(encoding="utf-8", errors="ignore")
    # A text spectrum needs at least one numeric value. Do not initialize the
    # instrument backend for empty files or unrelated notes in a batch import.
    if not re.search(r"\d", text):
        raise ValueError(f"No numeric x/y data found in {source}")
    return _read_table(source, text_xy_rows(text), on_warning)


def _read_jcamp_dx(path: str | Path) -> tuple[list[float], list[float]]:
    source = Path(path)
    lines = [line.partition("$$")[0].strip() for line in source.read_text(
        encoding="utf-8", errors="replace").splitlines()]
    meta = {}
    blocks = []
    active = False
    pairs = False
    for line in lines:
        if line.startswith("##"):
            key, _, value = line[2:].partition("=")
            key = key.strip().upper().replace(" ", "")
            active = key in {"XYDATA", "PEAKTABLE", "XYPOINTS"}
            if active:
                if blocks:
                    raise ValueError("Multiple JCAMP-DX data blocks are not supported.")
                layout = "".join(value.upper().split())
                pairs = key != "XYDATA" or layout == "(XY..XY)"
                if not pairs and layout != "(X++(Y..Y))":
                    raise ValueError(f"Unsupported JCAMP-DX layout: {value}")
            elif key in {"XFACTOR", "YFACTOR", "FIRSTX", "LASTX", "NPOINTS", "DELTAX"}:
                number = float(value)
                if not isfinite(number):
                    raise ValueError(f"Invalid JCAMP-DX {key}")
                meta[key] = number
        elif active and line and not line.startswith(("#", ";")):
            # Never extract digit fragments from compressed SQZ/DIF/DUP records.
            try:
                numbers = [float(token) for token in re.split(r"[,;\s]+", line.rstrip(",;"))]
            except ValueError as exc:
                if ramanchada2_available():
                    return _read_ramanchada2(source)
                raise ValueError("Unsupported JCAMP-DX encoding. Export uncompressed XY data.") from exc
            if len(numbers) < 2 or (pairs and len(numbers) % 2) or not all(map(isfinite, numbers)):
                raise ValueError("Invalid JCAMP-DX data row.")
            blocks.append(numbers)
    if not blocks:
        if ramanchada2_available():
            return _read_ramanchada2(source)
        raise ValueError(f"No supported JCAMP-DX data found in {source}")

    count = meta.get("NPOINTS")
    first, last = meta.get("FIRSTX"), meta.get("LASTX")
    step = meta.get("DELTAX")
    if step is None and count and count > 1 and first is not None and last is not None:
        step = (last - first) / (count - 1)
    xf, yf = meta.get("XFACTOR", 1.0), meta.get("YFACTOR", 1.0)
    rows = []
    for numbers in blocks:
        if pairs:
            rows.extend((x * xf, y * yf) for x, y in zip(numbers[::2], numbers[1::2], strict=True))
        else:
            if len(numbers) > 2 and not step:
                raise ValueError("JCAMP-DX requires DELTAX or FIRSTX, LASTX and NPOINTS for packed rows.")
            start = numbers[0] * xf
            rows.extend((start + i * (step or 0.), y * yf) for i, y in enumerate(numbers[1:]))
    if count is not None and len(rows) != count:
        raise ValueError(f"JCAMP-DX declares {count:g} points but contains {len(rows)}.")
    for expected, actual in ((first, rows[0][0]), (last, rows[-1][0])):
        if expected is not None and not isclose(expected, actual, rel_tol=1e-6, abs_tol=1e-6):
            raise ValueError("JCAMP-DX coordinates disagree with FIRSTX or LASTX.")
    if not all(isfinite(x) and isfinite(y) for x, y in rows):
        raise ValueError("Invalid scaled JCAMP-DX values.")
    return _clean_xy(*zip(*rows))


def _read_ramanchada2(path: str | Path) -> tuple[list[float], list[float]]:
    source = Path(path)
    try:
        import numpy as np
        from ramanchada2.spectrum import from_local_file
    except Exception as exc:
        raise ValueError(
            f"Format {source.suffix or source.name!r} needs the optional ramanchada2 importer. "
            "Install the project with the 'formats' extra or export the spectrum as TXT/CSV/JCAMP-DX."
        ) from exc
    try:
        spectrum = from_local_file(str(source))
        x = np.asarray(spectrum.x, dtype=float)
        y = np.asarray(spectrum.y, dtype=float)
    except Exception as exc:
        raise ValueError(f"ramanchada2 could not decode {source.name}: {exc}") from exc
    finite = np.isfinite(x) & np.isfinite(y)
    x = x[finite]
    y = y[finite]
    if len(x) == 0:
        raise ValueError(f"No finite x/y values found in {source}")
    return _clean_xy(x, y)


def _xlsx_shared_strings(zip_file: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in zip_file.namelist():
        return []
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    root = ET.fromstring(zip_file.read("xl/sharedStrings.xml"))
    values: list[str] = []
    for item in root.findall(".//m:si", ns):
        parts = [node.text or "" for node in item.findall(".//m:t", ns)]
        values.append("".join(parts))
    return values


def _xlsx_cell_text(cell, shared_strings: list[str]) -> str | None:
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    kind = cell.get("t")
    if kind == "inlineStr":
        return "".join(cell.itertext()).strip()
    text = cell.findtext("m:v", namespaces=ns)
    if not text or kind in {"e", "b"}:
        return None
    if kind == "s":
        try:
            index = int(text)
            text = shared_strings[index] if index >= 0 else None
        except (IndexError, ValueError):
            return None
    return text


def _xlsx_column(address: str) -> int:
    match = re.fullmatch(r"([A-Z]{1,3})[0-9]+", address.upper())
    if not match:
        raise ValueError(f"Invalid XLSX cell address: {address}")
    column = 0
    for letter in match[1]:
        column = column * 26 + ord(letter) - ord("A") + 1
    return column


def _first_sheet(archive: zipfile.ZipFile) -> str:
    if "xl/workbook.xml" not in archive.namelist():
        # Some instruments write a single worksheet without a workbook manifest.
        sheets = [name for name in archive.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", name)]
        if len(sheets) == 1:
            return sheets[0]
        raise ValueError("Cannot determine XLSX sheet order without workbook.xml.")
    book = ET.fromstring(archive.read("xl/workbook.xml"))
    sheet = book.find("{*}sheets/{*}sheet")
    if sheet is None:
        raise ValueError("No sheet in XLSX workbook.")
    rid = next((v for k, v in sheet.attrib.items() if k.endswith("}id")), None)
    if rid and "xl/_rels/workbook.xml.rels" in archive.namelist():
        links = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        for link in links:
            if link.get("Id") != rid or link.get("TargetMode") == "External":
                continue
            target = link.get("Target", "")
            member = posixpath.normpath(posixpath.join("xl", target)).lstrip("/")
            if member.startswith("xl/worksheets/") and member in archive.namelist():
                return member
    raise ValueError("Cannot resolve the first XLSX worksheet.")


def _read_xlsx(
    path: str | Path, *, on_warning: Callable[[str], None] | None = None,
) -> tuple[list[float], list[float], str]:
    source = Path(path)
    rows: list[tuple[int, dict[int, float]]] = []
    x_column = None
    headers = {}
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    try:
        with zipfile.ZipFile(source) as zip_file:
            sheet_name = _first_sheet(zip_file)
            shared_strings = _xlsx_shared_strings(zip_file)
            worksheet = ET.fromstring(zip_file.read(sheet_name))
            for index, row in enumerate(worksheet.findall(".//m:sheetData/m:row", ns), 1):
                values = {}
                column = 0
                for cell in row.findall("m:c", ns):
                    address = cell.get("r")
                    column = _xlsx_column(address) if address else column + 1
                    text = _xlsx_cell_text(cell, shared_strings)
                    value = numeric_value(text)
                    if value is not None:
                        values[column] = value
                    elif not rows and text:
                        headers[column] = text
                        if x_column is None and (text.strip().casefold() == "x" or axis_header(text)):
                            x_column = column
                if values:
                    rows.append((int(row.get("r", index)), values))
    except (zipfile.BadZipFile, ET.ParseError) as exc:
        raise ValueError(f"{source} is not a valid XLSX file") from exc
    # Keep one adjacent pair for the entire sheet, even if a later column is denser.
    if x_column is None:
        x_column = min((min(values) for _, values in rows), default=1)
    pairs = ((i, values.get(x_column), values.get(x_column + 1)) for i, values in rows)
    x, y = _read_table(source, pairs, on_warning)
    header = ",".join(headers.get(i, "") for i in (x_column, x_column + 1))
    return x, y, header


def read_spectrum_xy(
    path: str | Path, *, on_warning: Callable[[str], None] | None = None,
) -> tuple[list[float], list[float]]:
    source = Path(path)
    suffix = source.suffix.lower()
    if suffix in SPREADSHEET_SUFFIXES:
        return _read_xlsx(source, on_warning=on_warning)[:2]
    if suffix in JCAMP_SUFFIXES:
        return _read_jcamp_dx(source)
    if suffix in OPTIONAL_RAMANCHADA_SUFFIXES:
        return _read_ramanchada2(source)
    return _read_xy_text(source, on_warning=on_warning)


def load_xy_spectrum(
    path: str | Path,
    *,
    kind: str | SignalKind | None = None,
    name: str = "",
    reference: bool = False,
    on_warning: Callable[[str], None] | None = None,
) -> ObservedSpectrum | ReferenceSpectrum:
    source = Path(path)
    header = None
    if source.suffix.lower() in SPREADSHEET_SUFFIXES:
        x, y, header = _read_xlsx(source, on_warning=on_warning)
    else:
        x, y = read_spectrum_xy(path, on_warning=on_warning)
    resolved_kind = spectrum_kind(kind)
    guess = guess_spectrum_metadata(source, x=x, y=y, kind_hint=resolved_kind, table_header=header)
    if resolved_kind == SignalKind.UNKNOWN:
        resolved_kind = guess.kind
    kwargs = {
        "x": x,
        "y": y,
        "kind": resolved_kind,
        "name": name or source.stem,
        "source_path": str(source),
        "x_unit": guess.x_unit,
        "y_unit": guess.y_unit,
    }
    if reference:
        return ReferenceSpectrum(**kwargs)
    return ObservedSpectrum(**kwargs)


def load_raman_spectrum(
    path: str | Path, *, name: str = "", reference: bool = False,
    on_warning: Callable[[str], None] | None = None,
) -> ObservedSpectrum | ReferenceSpectrum:
    if has_explicit_infrared_metadata(Path(path)):
        raise ValueError("Infrared spectra are not supported in this Raman-only application.")
    return load_xy_spectrum(path, kind=SignalKind.RAMAN, name=name, reference=reference, on_warning=on_warning)
