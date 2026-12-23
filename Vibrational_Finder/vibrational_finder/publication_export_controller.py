from __future__ import annotations

import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Protocol

from vibrational_finder.plot_export.options import FORMAT_FILTERS, RASTER, PlotExportFormat, PlotExportOptions


_SIGNATURES = {
    PlotExportFormat.SVG: (b"<?xml", b"<svg"),
    PlotExportFormat.PDF: (b"%PDF-",),
    PlotExportFormat.PNG: (b"\x89PNG\r\n\x1a\n",),
    PlotExportFormat.JPG: (b"\xff\xd8\xff",),
}


class PublicationFigure(Protocol):
    """A captured plot with a renderer for the common publication formats."""

    def write(self, options: PlotExportOptions, destination: Path) -> None: ...


class PublicationExportController:
    """Validate the request and commit a complete figure to its destination."""

    def export(
        self, figure: PublicationFigure, options: PlotExportOptions, destination: str | Path, *,
        overwrite: bool = False,
    ) -> Path:
        target = Path(destination)
        suffixes = FORMAT_FILTERS[options.format][1]
        if target.suffix.lower() not in suffixes:
            raise ValueError(f"Choose a filename ending in {' or '.join(suffixes)}.")
        if options.format in RASTER:
            width, height = options.pixel_size()
            # Raster backends allocate one or more 32-bit surfaces at the output size.
            if width * height > 120_000_000 or max(width, height) > 65_500:
                raise ValueError("The raster image is too large. Reduce the width or resolution.")
        if not overwrite and os.path.lexists(target):
            raise FileExistsError(target)
        with NamedTemporaryFile(dir=target.parent, suffix=target.suffix, delete=False) as output:
            temporary = Path(output.name)
        try:
            figure.write(options, temporary)
            with temporary.open("rb") as output:
                if not output.read(16).lstrip().startswith(_SIGNATURES[options.format]):
                    raise ValueError(f"Could not produce a valid {options.format.value.upper()} figure.")
            if overwrite:
                os.replace(temporary, target)
            elif os.name == "nt":
                # On Windows rename fails if the destination already exists.
                temporary.rename(target)
            else:
                os.link(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        return target

