"""Native projects are independent of optional spectrum importers."""

from importlib import import_module
from typing import TYPE_CHECKING

from vibrational_finder.io.project_io import PORTABLE_PROJECT_SUFFIX, load_project, save_project
from vibrational_finder.io.project_sqlite import history as project_history, read_spectrum as load_project_spectrum

if TYPE_CHECKING:
    from vibrational_finder.io.autodetect import SpectrumImportGuess, guess_spectrum_metadata
    from vibrational_finder.io.xy_loader import (
        load_xy_spectrum, ramanchada2_available, read_spectrum_xy, supported_spectrum_extensions,
    )

__all__ = [
    "SpectrumImportGuess",
    "PORTABLE_PROJECT_SUFFIX",
    "guess_spectrum_metadata",
    "load_project",
    "load_project_spectrum",
    "project_history",
    "load_xy_spectrum",
    "ramanchada2_available",
    "read_spectrum_xy",
    "save_project",
    "supported_spectrum_extensions",
]

_IMPORTER_MODULES = {
    "SpectrumImportGuess": ".autodetect",
    "guess_spectrum_metadata": ".autodetect",
    "load_xy_spectrum": ".xy_loader",
    "ramanchada2_available": ".xy_loader",
    "read_spectrum_xy": ".xy_loader",
    "supported_spectrum_extensions": ".xy_loader",
}


def __getattr__(name: str):
    module = _IMPORTER_MODULES.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module, __name__), name)
    globals()[name] = value
    return value
