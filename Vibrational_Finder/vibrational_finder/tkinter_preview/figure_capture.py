"""Record the Tk plot's drawing commands as a detached vector figure."""

from tkinter import font as tkfont

from vibrational_finder.plot_export.portable import Lettering, PortableFigure, Shape, ellipse_path, rectangle_path


_LAYERS = {
    "grid": "Grid", "spectrum-trace": "Observed", "plugin-curve": "Plugin overlays",
    "reference-profile": "Reference profile", "reference": "Reference bands",
    "spectrum-mark": "Observed bands", "peak-label": "Peak labels", "legend": "Legend",
    "processed-spectrum": "Processed", "background-profile": "Background",
    "reference-ticks": "Reference ticks", "reference-marker": "Reference markers",
    "unassigned-bands": "Unassigned bands",
}


class FigureCapture:
    def __init__(self, canvas, width, height):
        self.canvas = canvas
        self.figure = PortableFigure(width, height)
        self._fonts = {}
        self._bounds = {}
        self._color_cache = {}
        self.create_rectangle(0, 0, width, height, fill=canvas.cget("background"), layer="Background")

    def _color(self, value):
        if value not in self._color_cache:
            self._color_cache[value] = "#%02x%02x%02x" % tuple(c // 257 for c in self.canvas.winfo_rgb(value))
        return self._color_cache[value]

    def _append(self, shape):
        self.figure.elements.append(shape)
        return len(self.figure.elements) - 1

    def create_line(self, *coords, fill, width=1., dash=(), layer="Axes", tags=(), **_):
        points = tuple(zip(coords[::2], coords[1::2], strict=True))
        if len(points) < 2:
            return
        path = (("M", points[0]), *(("L", pair) for pair in points[1:]))
        return self._append(Shape(path, _LAYERS.get(tags[0], layer) if tags else layer,
                                  stroke=self._color(fill), width=width, dash=dash))

    def create_rectangle(self, *coords, fill="", outline="", layer="Axes", tags=(), width=1.):
        return self._append(Shape(rectangle_path(*coords), _LAYERS.get(tags[0], layer) if tags else layer,
                                  self._color(fill) if fill else "",
                                  self._color(outline) if outline else "", width=width))

    def create_polygon(self, *coords, fill="", outline="", tags=()):
        points = tuple(zip(coords[::2], coords[1::2], strict=True))
        path = (("M", points[0]), *(("L", pair) for pair in points[1:]), ("Z", ()))
        return self._append(Shape(path, _LAYERS.get(tags[0], "Observed bands") if tags else "Observed bands",
                                  self._color(fill) if fill else "", self._color(outline) if outline else ""))

    def create_oval(self, *coords, fill="", outline="", layer="Observed bands", tags=()):
        return self._append(Shape(ellipse_path(*coords), _LAYERS.get(tags[0], layer) if tags else layer,
                                  self._color(fill) if fill else "",
                                  self._color(outline) if outline else ""))

    def create_text(self, x, y, *, text, fill, font="TkDefaultFont", anchor="center", angle=0., layer="Axes", tags=()):
        if font not in self._fonts:
            self._fonts[font] = tkfont.Font(root=self.canvas, font=font)
        native = self._fonts[font]
        font_info = native.actual()
        size = font_info["size"]
        pixels = self.canvas.winfo_fpixels(f"{size}p") if size > 0 else abs(size)
        lines = text.split("\n")
        widths = [native.measure(line) for line in lines]
        advance = native.metrics("linespace")
        width, height = max(widths), advance * len(lines)
        left = x if anchor in ("w", "nw", "sw") else x - width if anchor in ("e", "ne", "se") else x - width / 2
        top = y if anchor in ("n", "ne", "nw") else y - height if anchor in ("s", "se", "sw") else y - height / 2
        layer = _LAYERS.get(tags[0], layer) if tags else layer
        index = len(self.figure.elements)
        for row, line in enumerate(lines):
            if line:
                self._append(Lettering(line, left + (width - widths[row]) / 2,
                                       top + native.metrics("ascent") + row * advance, (x, y),
                                       float(angle), font_info["family"], pixels, self._color(fill), layer,
                                       font_info["weight"] == "bold", font_info["slant"] == "italic"))
        self._bounds[index] = left, top, left + width, top + height
        return index

    def bbox(self, item):
        return self._bounds.get(item)

    def tag_lower(self, item, below):
        shape = self.figure.elements.pop(item)
        self.figure.elements.insert(below, shape)
