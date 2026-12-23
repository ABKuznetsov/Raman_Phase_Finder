"""Detached vector figures used by frontends without a Qt graphics scene."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass, field
from itertools import groupby
from math import cos, radians, sin
from pathlib import Path
from xml.etree import ElementTree as ET
import sys
import zlib

from .options import RASTER, PlotExportFormat, PlotExportOptions, SvgTextMode


SVG_NS = "http://www.w3.org/2000/svg"
INKSCAPE_NS = "http://www.inkscape.org/namespaces/inkscape"
_KAPPA = 0.5522847498307936
Operation = tuple[str, tuple[float, ...]]


@dataclass(frozen=True, slots=True)
class Shape:
    operations: tuple[Operation, ...]
    layer: str
    fill: str = ""
    stroke: str = ""
    width: float = 1.
    dash: tuple[float, ...] = ()


@dataclass(frozen=True, slots=True)
class Lettering:
    text: str
    x: float
    y: float
    origin: tuple[float, float]
    angle: float
    family: str
    size: float
    color: str
    layer: str
    bold: bool = False
    italic: bool = False


def ellipse_path(x0, y0, x1, y1) -> tuple[Operation, ...]:
    x, y = (x0 + x1) / 2., (y0 + y1) / 2.
    rx, ry = (x1 - x0) / 2., (y1 - y0) / 2.
    kx, ky = rx * _KAPPA, ry * _KAPPA
    return (
        ("M", (x + rx, y)),
        ("C", (x + rx, y + ky, x + kx, y + ry, x, y + ry)),
        ("C", (x - kx, y + ry, x - rx, y + ky, x - rx, y)),
        ("C", (x - rx, y - ky, x - kx, y - ry, x, y - ry)),
        ("C", (x + kx, y - ry, x + rx, y - ky, x + rx, y)),
        ("Z", ()),
    )


def rectangle_path(x0, y0, x1, y1) -> tuple[Operation, ...]:
    return (("M", (x0, y0)), ("L", (x1, y0)), ("L", (x1, y1)), ("L", (x0, y1)), ("Z", ()))


def positioned_text(item: Lettering, operations) -> Shape:
    """Place baseline-relative outlines into the canvas coordinate system."""
    ox, oy = item.origin
    angle = radians(item.angle)
    c, s = cos(angle), sin(angle)
    result = []
    for verb, points in operations:
        rotated = []
        for x, y in zip(points[::2], points[1::2], strict=True):
            x += item.x - ox
            y += item.y - oy
            rotated.extend((ox + c * x + s * y, oy + c * y - s * x))
        result.append((verb, tuple(rotated)))
    return Shape(tuple(result), item.layer, fill=item.color)


@dataclass(slots=True)
class PortableFigure:
    width: int
    height: int
    elements: list[Shape | Lettering] = field(default_factory=list)

    def write(self, options: PlotExportOptions, destination: Path) -> None:
        outlined = options.format is not PlotExportFormat.SVG or options.svg_text_mode is SvgTextMode.CURVES
        if not outlined:
            _write_svg(self, self.elements, options, destination)
            return
        if sys.platform == "win32":
            from .windows_renderer import WindowsRenderer

            renderer = WindowsRenderer()
        else:
            from .agg_renderer import AggRenderer

            renderer = nullcontext(AggRenderer())
        with renderer as backend:
            shapes = [positioned_text(item, backend.outline(item)) if isinstance(item, Lettering) else item
                      for item in self.elements]
            if options.format is PlotExportFormat.SVG:
                _write_svg(self, shapes, options, destination)
            elif options.format is PlotExportFormat.PDF:
                _write_pdf(self, shapes, options, destination)
            elif options.format in RASTER:
                backend.raster(self, shapes, options, destination)


def _n(value: float) -> str:
    return f"{float(value):.6f}".rstrip("0").rstrip(".") or "0"


def _numbers(values) -> str:
    return " ".join(map(_n, values))


def _write_svg(figure, elements, options, path):
    ET.register_namespace("inkscape", INKSCAPE_NS)
    root = ET.Element("svg", {
        "xmlns": SVG_NS, "version": "1.1",
        "viewBox": f"0 0 {figure.width} {figure.height}",
        "width": f"{_n(options.width_mm)}mm", "height": f"{_n(options.height_mm)}mm",
        "data-text-mode": options.svg_text_mode.value,
        "data-font-families": ", ".join(sorted({item.family for item in figure.elements if isinstance(item, Lettering)})),
    })
    for index, (layer, items) in enumerate(groupby(elements, key=lambda item: item.layer), 1):
        group = ET.SubElement(root, "g", {"id": f"layer-{index}", f"{{{INKSCAPE_NS}}}groupmode": "layer",
                                          f"{{{INKSCAPE_NS}}}label": layer})
        for item in items:
            if isinstance(item, Lettering):
                attributes = {
                    "x": _n(item.x), "y": _n(item.y), "fill": item.color,
                    "font-family": item.family, "font-size": _n(item.size),
                }
                if item.angle:
                    attributes["transform"] = f"rotate({_numbers((-item.angle, *item.origin))})"
                if item.bold:
                    attributes["font-weight"] = "bold"
                if item.italic:
                    attributes["font-style"] = "italic"
                ET.SubElement(group, "text", attributes).text = item.text
                continue
            if not item.operations:
                continue
            attributes = {
                "d": " ".join(verb + _numbers(points) for verb, points in item.operations),
                "fill": item.fill or "none",
            }
            if item.stroke:
                attributes.update(stroke=item.stroke, **{"stroke-width": _n(item.width), "stroke-linejoin": "round"})
                if item.dash:
                    attributes["stroke-dasharray"] = _numbers(item.dash)
            ET.SubElement(group, "path", attributes)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


def rgb(color: str) -> tuple[int, int, int]:
    return tuple(bytes.fromhex(color.removeprefix("#")))


def _rgb_pdf(color):
    return _numbers(channel / 255. for channel in rgb(color))


def _write_pdf(figure, shapes, options, path):
    """Write one vector page, using the same glyph outlines as SVG curves."""
    width, height = (size * 72 / 25.4 for size in (options.width_mm, options.height_mm))
    stream = [f"q {_numbers((width / figure.width, 0, 0, -height / figure.height, 0, height))} cm", "1 j"]
    for item in shapes:
        if not item.operations:
            continue
        if item.fill:
            stream.append(f"{_rgb_pdf(item.fill)} rg")
        if item.stroke:
            stream.extend((f"{_rgb_pdf(item.stroke)} RG", f"{_n(item.width)} w", f"[{_numbers(item.dash)}] 0 d"))
        for verb, coords in item.operations:
            stream.append("h" if verb == "Z" else f"{_numbers(coords)} {verb.lower()}")
        stream.append("B" if item.stroke and item.fill else "S" if item.stroke else "f")
    stream.append("Q")
    content = zlib.compress("\n".join(stream).encode("ascii"))
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
        (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {_numbers((width, height))}] "
         "/Resources << >> /Contents 4 0 R >>").encode("ascii"),
        f"<< /Length {len(content)} /Filter /FlateDecode >>\nstream\n".encode("ascii") + content + b"\nendstream",
    )
    with path.open("wb") as output:
        output.write(b"%PDF-1.4\n%\xc2\xb5\xc2\xb6\n")
        positions = []
        for i, body in enumerate(objects, 1):
            positions.append(output.tell())
            output.write(f"{i} 0 obj\n".encode("ascii") + body + b"\nendobj\n")
        xref = output.tell()
        output.write(f"xref\n0 {len(objects)+1}\n0000000000 65535 f \n".encode("ascii"))
        for offset in positions:
            output.write(f"{offset:010} 00000 n \n".encode("ascii"))
        output.write(f"trailer\n<< /Root 1 0 R /Size {len(objects)+1} >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii"))
