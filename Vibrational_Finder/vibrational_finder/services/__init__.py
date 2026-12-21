"""Services are loaded independently; project and card I/O do not load databases."""

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from vibrational_finder.services.editable_reference import EditableReferenceSource, write_editable_reference
    from vibrational_finder.services.folder_library import FolderLibrarySource
    from vibrational_finder.services.public_sources import NistWebBookSource, SdbsSource, SpectraBaseSource
    from vibrational_finder.services.rod_source import RodSource
    from vibrational_finder.services.rruff_source import RruffSource
    from vibrational_finder.services.source_registry import SourceRegistry
    from vibrational_finder.services.spectroscopy_source_catalog import (
        SourceDescriptor, SourceStatus, SpectroscopySourceCatalog,
    )
    from vibrational_finder.services.user_library import UserLibrarySource

_EXPORT_MODULES = {
    "EditableReferenceSource": ".editable_reference",
    "FolderLibrarySource": ".folder_library",
    "NistWebBookSource": ".public_sources",
    "RruffSource": ".rruff_source",
    "RodSource": ".rod_source",
    "SdbsSource": ".public_sources",
    "SourceRegistry": ".source_registry",
    "SourceDescriptor": ".spectroscopy_source_catalog",
    "SourceStatus": ".spectroscopy_source_catalog",
    "SpectroscopySourceCatalog": ".spectroscopy_source_catalog",
    "SpectraBaseSource": ".public_sources",
    "UserLibrarySource": ".user_library",
    "write_editable_reference": ".editable_reference",
}
__all__ = list(_EXPORT_MODULES)


def __getattr__(name: str):
    module = _EXPORT_MODULES.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module, __name__), name)
    globals()[name] = value
    return value
