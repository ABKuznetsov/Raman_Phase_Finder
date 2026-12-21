from __future__ import annotations

import csv
from pathlib import Path

from .axis_units import axis_unit
from .models import SignalTrace


def _export_axis(spectrum: SignalTrace) -> tuple[str, str]:
    if len(spectrum.x) != len(spectrum.y):
        raise ValueError("Spectrum axis and intensity lengths differ.")
    unit = axis_unit(spectrum.x_unit)
    if unit == "cm-1":
        return ("Raman shift (cm-1)" if spectrum.kind.value == "raman" else "Wavenumber (cm-1)", "1/CM")
    if unit == "nm":
        return "Wavelength (nm)", "NM"
    if unit == "eV":
        return "Energy (eV)", "EV"
    raise ValueError(f"Unsupported spectrum axis unit: {spectrum.x_unit}")


def write_match_table(path: str | Path, rows: list[dict[str, object]]) -> None:
    target = Path(path)
    fieldnames: list[str] = []
    for row in rows:
        for key in row:
            if key not in fieldnames:
                fieldnames.append(key)
    with target.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def write_spectrum_csv(path: str | Path, spectrum: SignalTrace) -> None:
    label, _ = _export_axis(spectrum)
    target = Path(path)
    with target.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow([label, f"Intensity ({spectrum.y_unit})"])
        writer.writerows(zip(spectrum.x, spectrum.y))


def write_spectrum_jcamp(path: str | Path, spectrum: SignalTrace) -> None:
    target = Path(path)
    _, unit = _export_axis(spectrum)
    data_type = "RAMAN SPECTRUM" if spectrum.kind.value == "raman" else "INFRARED SPECTRUM"
    with target.open("w", newline="\n", encoding="ascii", errors="replace") as handle:
        handle.write(f"##TITLE={spectrum.name or target.stem}\n")
        handle.write("##JCAMP-DX=5.01\n")
        handle.write(f"##DATA TYPE={data_type}\n")
        handle.write(f"##XUNITS={unit}\n")
        handle.write(f"##YUNITS={spectrum.y_unit}\n")
        handle.write(f"##NPOINTS={len(spectrum.x)}\n")
        handle.write("##XYDATA=(X++(Y..Y))\n")
        for x_value, y_value in zip(spectrum.x, spectrum.y):
            handle.write(f"{float(x_value)}, {float(y_value)}\n")
        handle.write("##END=\n")
