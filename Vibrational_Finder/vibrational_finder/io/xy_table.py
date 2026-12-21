"""Column-preserving XY rows shared by spectrum loading and metadata detection."""

from __future__ import annotations

from collections.abc import Iterator
import csv
from math import isfinite


XYRow = tuple[int, float | None, float | None]


def numeric_value(text: str | None) -> float | None:
    if not text:
        return None
    try:
        value = float(text.replace(",", "."))
    except ValueError:
        return None
    return value if isfinite(value) else None


def _delimiter(lines: list[str]) -> str | None:
    # Decide once per table. A lone "100,5" can be a truncated row in a
    # semicolon-separated file, so a comma alone cannot settle the dialect.
    fallback = ","
    for line in lines:
        if not line or line.lstrip().startswith(("#", ";", "//", "$$")):
            continue
        directive = line.strip(' "').lower()
        if len(directive) == 5 and directive.startswith("sep=") and directive[-1] in ";,\t":
            return directive[-1]
        for delimiter in (";", "\t"):
            if delimiter not in line:
                continue
            if numeric_value(line.partition(delimiter)[0].strip().strip('"')) is not None:
                return delimiter
            # A header is the only evidence left if every Y cell is absent.
            if "," not in line:
                fallback = delimiter
        parts = line.split(maxsplit=2)
        if (len(parts) >= 2 and not parts[0].endswith(",") and not parts[1].startswith(",")
                and numeric_value(parts[0]) is not None and numeric_value(parts[1]) is not None):
            return None  # Plain whitespace, including aligned columns.
    return fallback


def text_xy_rows(text: str) -> Iterator[XYRow]:
    lines = text.removeprefix("\ufeff").splitlines()
    delimiter = _delimiter(lines)
    if delimiter is None:
        records = ((i, line.split(maxsplit=2)) for i, line in enumerate(lines, 1))
    else:
        reader = csv.reader(lines, delimiter=delimiter, skipinitialspace=True)
        records = ((reader.line_num, fields) for fields in reader)
    for number, fields in records:
        if not fields or fields[0].lstrip().startswith(("#", ";", "//", "$$")):
            continue
        x = numeric_value(fields[0])
        y = numeric_value(fields[1]) if len(fields) > 1 else None
        yield number, x, y
