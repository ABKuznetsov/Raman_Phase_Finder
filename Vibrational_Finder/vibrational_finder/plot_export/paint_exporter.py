from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QByteArray, QFile, QIODevice, QMarginsF, QRectF, QSizeF, Qt
from PySide6.QtGui import QImage, QImageWriter, QPageLayout, QPageSize, QPainter, QPdfWriter

from .options import PlotExportFormat, PlotExportOptions
from .snapshot import FrozenCanvas
from .svg_exporter import LayeredSvgExporter


def _paint_scene(snapshot: FrozenCanvas, painter: QPainter, target: QRectF) -> None:
    snapshot.export_items()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    snapshot.scene.render(
        painter,
        target,
        snapshot.source_rect,
        Qt.AspectRatioMode.IgnoreAspectRatio,
    )


def render_raster(snapshot: FrozenCanvas, options: PlotExportOptions) -> QImage:
    if options.format not in {PlotExportFormat.PNG, PlotExportFormat.JPG}:
        raise ValueError("render_raster requires PNG or JPG options")
    width, height = options.pixel_size()
    image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    if image.isNull():
        raise MemoryError(f"Could not allocate {width}x{height} export image")
    # AxisItem creates tick text during painting. Use the live canvas's logical
    # DPI for that paint pass; the requested publication DPI is metadata and is
    # applied only after QPainter has finished.
    image.setDotsPerMeterX(round(float(snapshot.widget.logicalDpiX()) / 0.0254))
    image.setDotsPerMeterY(round(float(snapshot.widget.logicalDpiY()) / 0.0254))
    image.fill(snapshot.background.color())
    painter = QPainter(image)
    try:
        _paint_scene(
            snapshot,
            painter,
            QRectF(0.0, 0.0, float(width), float(height)),
        )
    finally:
        painter.end()
    dots_per_metre = round(options.dpi / 0.0254)
    image.setDotsPerMeterX(dots_per_metre)
    image.setDotsPerMeterY(dots_per_metre)
    return image


def _write_raster_image(image: QImage, options: PlotExportOptions, destination: Path) -> None:
    encoding = b"png" if options.format is PlotExportFormat.PNG else b"jpg"
    writer = QImageWriter(str(destination), QByteArray(encoding))
    if options.format is PlotExportFormat.JPG:
        writer.setQuality(options.jpeg_quality)
    if not writer.write(image):
        raise RuntimeError(f"Could not encode {options.format.value.upper()}: {writer.errorString()}")


def write_vector_pdf(snapshot: FrozenCanvas, options: PlotExportOptions, device: QIODevice) -> None:
    if options.format is not PlotExportFormat.PDF:
        raise ValueError("write_vector_pdf requires PDF options")
    snapshot.export_items()
    writer = QPdfWriter(device)
    # PDF geometry is vector and resolution-independent. Matching the live
    # device's logical DPI keeps dynamically painted axis text WYSIWYG.
    writer.setResolution(max(72, int(snapshot.widget.logicalDpiX())))
    page_size = QPageSize(
        QSizeF(options.width_mm, options.height_mm),
        QPageSize.Unit.Millimeter,
        "Publication figure",
        QPageSize.SizeMatchPolicy.ExactMatch,
    )
    writer.setPageSize(page_size)
    writer.setPageMargins(QMarginsF(0.0, 0.0, 0.0, 0.0), QPageLayout.Unit.Millimeter)
    painter = QPainter(writer)
    if not painter.isActive():
        raise RuntimeError("Could not start PDF painter")
    try:
        target = QRectF(0.0, 0.0, float(writer.width()), float(writer.height()))
        painter.fillRect(target, snapshot.background)
        _paint_scene(
            snapshot,
            painter,
            target,
        )
    finally:
        painter.end()
    del writer


def _write_svg(snapshot: FrozenCanvas, options: PlotExportOptions, destination: Path) -> None:
    data = LayeredSvgExporter().render(snapshot, options)
    file = QFile(str(destination))
    if not file.open(QIODevice.OpenModeFlag.WriteOnly | QIODevice.OpenModeFlag.Truncate):
        raise OSError(file.errorString())
    try:
        if file.write(data) != len(data) or not file.flush():
            raise OSError(file.errorString())
    finally:
        file.close()


def _write_pdf(snapshot: FrozenCanvas, options: PlotExportOptions, destination: Path) -> None:
    file = QFile(str(destination))
    if not file.open(QIODevice.OpenModeFlag.WriteOnly | QIODevice.OpenModeFlag.Truncate):
        raise OSError(file.errorString())
    try:
        write_vector_pdf(snapshot, options, file)
        if not file.flush():
            raise OSError(file.errorString())
    finally:
        file.close()


def write_frozen_canvas(snapshot: FrozenCanvas, options: PlotExportOptions, destination: Path) -> None:
    if options.format in {PlotExportFormat.PNG, PlotExportFormat.JPG}:
        _write_raster_image(render_raster(snapshot, options), options, destination)
    elif options.format is PlotExportFormat.PDF:
        _write_pdf(snapshot, options, destination)
    elif options.format is PlotExportFormat.SVG:
        _write_svg(snapshot, options, destination)
    else:
        raise ValueError(f"Unsupported export format: {options.format.value}")


def export_frozen_canvas(snapshot: FrozenCanvas, options: PlotExportOptions, destination: str | Path) -> None:
    from vibrational_finder.publication_export_controller import PublicationExportController

    PublicationExportController().export(snapshot, options, destination, overwrite=True)
