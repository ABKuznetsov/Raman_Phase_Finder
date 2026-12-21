"""Coordinate units shared by the lightweight readers, writers and matching."""

def axis_unit(unit: str) -> str:
    normalized = unit.casefold().replace(" ", "").replace("−", "-").replace("⁻¹", "-1")
    if normalized in {"cm-1", "cm^-1", "cm**-1", "1/cm"}:
        return "cm-1"
    return {"nm": "nm", "ev": "eV"}.get(normalized, unit.strip())


def require_shift(unit: str, role: str = "Experimental") -> None:
    if axis_unit(unit) != "cm-1":
        raise ValueError(
            f"{role} axis is {unit or 'unknown'}. Raman matching requires Raman shift in cm-1. "
            "Convert wavelengths using the excitation wavelength before matching."
        )
