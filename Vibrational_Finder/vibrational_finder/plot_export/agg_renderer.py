"""Use the noninteractive Matplotlib renderer on platforms without Windows GDI+."""

from math import inf, nextafter

from .options import PlotExportFormat


class AggRenderer:
    def __init__(self):
        try:
            import matplotlib  # noqa: F401
        except ImportError as exc:
            raise RuntimeError("Tk publication rendering on macOS and Linux requires Matplotlib.") from exc

    def outline(self, item):
        from matplotlib.font_manager import FontProperties
        from matplotlib.path import Path
        from matplotlib.textpath import TextPath

        font = FontProperties(family=item.family, weight="bold" if item.bold else "normal",
                              style="italic" if item.italic else "normal")
        last = (0., 0.)
        operations = []
        for vertices, code in TextPath((0, 0), item.text, size=item.size, prop=font).iter_segments():
            xy = tuple(value if i % 2 == 0 else -value for i, value in enumerate(vertices))
            if code == Path.CURVE3:
                x0, y0 = last
                x1, y1, x2, y2 = xy
                operations.append(("C", ((x0 + 2*x1) / 3, (y0 + 2*y1) / 3, (x2 + 2*x1) / 3, (y2 + 2*y1) / 3, x2, y2)))
            elif code == Path.CLOSEPOLY:
                operations.append(("Z", ()))
            else:
                operations.append(({Path.MOVETO: "M", Path.LINETO: "L", Path.CURVE4: "C"}[code], xy))
            last = xy[-2:]
        return operations

    def raster(self, snapshot, shapes, options, destination):
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure
        from matplotlib.path import Path
        from matplotlib.patches import PathPatch
        from matplotlib.transforms import Affine2D

        width, height = options.pixel_size()
        figure = Figure(figsize=tuple(nextafter(size / options.dpi, inf) for size in (width, height)),
                        dpi=options.dpi, facecolor="white")
        canvas = FigureCanvasAgg(figure)
        sx, sy = width / snapshot.width, height / snapshot.height
        transform = Affine2D().scale(sx, -sy).translate(0, height)
        for shape in shapes:
            vertices, codes = [], []
            for verb, values in shape.operations:
                if verb == "Z":
                    vertices.append((0, 0))
                    codes.append(Path.CLOSEPOLY)
                    continue
                pairs = tuple(zip(values[::2], values[1::2], strict=True))
                vertices.extend(pairs)
                codes.extend(({"M": Path.MOVETO, "L": Path.LINETO, "C": Path.CURVE4}[verb],) * len(pairs))
            if not vertices:
                continue
            scale = sx * 72 / options.dpi
            item = PathPatch(Path(vertices, codes), transform=transform, facecolor=shape.fill or "none",
                             edgecolor=shape.stroke or "none", linewidth=shape.width * scale, joinstyle="round")
            if shape.dash:
                item.set_linestyle((0, tuple(interval * scale for interval in shape.dash)))
            figure.add_artist(item)
        if options.format is PlotExportFormat.JPG:
            canvas.print_jpg(str(destination), pil_kwargs={"quality": options.jpeg_quality})
        else:
            canvas.print_png(str(destination))
