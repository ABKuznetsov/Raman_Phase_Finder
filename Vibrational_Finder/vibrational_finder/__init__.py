from pathlib import Path as _Path

# A source checkout and a full Python wheel expose Qt under its public import
# name. Installed hosts mount the verified plugin ZIP only when Qt is selected.
_package = _Path(__file__).resolve().parent
_base = _package.parent
if _base.name == "Vibrational_Finder":
    _base = _base.parent
_plugin_root = _base / "desktop_plugins"
_source_plugins = not (_base / "toolkit/components.json").is_file()
if _source_plugins and (_plugin_root / "qt/ui/__init__.py").is_file():
    __path__.append(str(_plugin_root / "qt"))

from vibrational_finder.models import (
    CompoundCandidate,
    ObservedSpectrum,
    ReferenceSpectrum,
    ReferenceBandSet,
    SpectralBand,
    VibrationalMatchResult,
)

__all__ = [
    "CompoundCandidate",
    "ObservedSpectrum",
    "ReferenceSpectrum",
    "ReferenceBandSet",
    "SpectralBand",
    "VibrationalMatchResult",
]
