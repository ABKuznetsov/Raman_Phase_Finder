"""Use Windows GDI+ for fonts and raster encoding in the offline Tk runtime."""

from __future__ import annotations

from contextlib import contextmanager
import ctypes as c
from uuid import UUID

from .options import PlotExportFormat
from .portable import rgb


_P = c.c_void_p
_I = c.c_int
_F = c.c_float
_U = c.c_uint32
_W = c.c_wchar_p
_PF, _PP = c.POINTER(_F), c.POINTER(_P)
_UNIT_PIXEL = 2


class _Point(c.Structure):
    _fields_ = [("x", _F), ("y", _F)]


class _Rect(c.Structure):
    _fields_ = [("x", _F), ("y", _F), ("width", _F), ("height", _F)]


class _Startup(c.Structure):
    _fields_ = [("version", _U), ("callback", _P), ("background_thread", _I), ("external_codecs", _I)]


class _Guid(c.Structure):
    _fields_ = [("value", c.c_ubyte * 16)]

    @classmethod
    def parse(cls, value):
        return cls((c.c_ubyte * 16).from_buffer_copy(UUID(value).bytes_le))


class _Parameter(c.Structure):
    _fields_ = [("guid", _Guid), ("count", _U), ("kind", _U), ("value", _P)]


class _Parameters(c.Structure):
    _fields_ = [("count", _U), ("parameter", _Parameter * 1)]


_JPEG = _Guid.parse("557cf401-1a04-11d3-9a73-0000f81ef32e")
_PNG = _Guid.parse("557cf406-1a04-11d3-9a73-0000f81ef32e")
_JPEG_QUALITY = _Guid.parse("1d5be4b5-fa4a-452d-9cdd-5db35105e7eb")


class WindowsRenderer:
    def __enter__(self):
        self._dll = c.WinDLL("gdiplus")
        self._token = c.c_size_t()
        self._check("GdiplusStartup", (c.POINTER(c.c_size_t), c.POINTER(_Startup), _P),
                    c.byref(self._token), c.byref(_Startup(1, None, 0, 1)), None)
        return self

    def __exit__(self, *args):
        shutdown = self._dll.GdiplusShutdown
        shutdown.argtypes, shutdown.restype = (c.c_size_t,), None
        shutdown(self._token)

    def _status(self, name, types, *args):
        func = getattr(self._dll, name)
        func.argtypes, func.restype = types, _I
        return func(*args)

    def _check(self, name, types, *args):
        status = self._status(name, types, *args)
        if status:
            raise OSError(f"Windows graphics operation {name} failed (GDI+ status {status}).")

    @contextmanager
    def _object(self, create, destroy, types=(), *args, out_first=False):
        handle = _P()
        if out_first:
            self._check(create, (_PP, *types), c.byref(handle), *args)
        else:
            self._check(create, (*types, _PP), *args, c.byref(handle))
        try:
            yield handle
        finally:
            self._status(destroy, (_P,), handle)

    @contextmanager
    def _font(self, family):
        handle = _P()
        status = self._status("GdipCreateFontFamilyFromName", (_W, _P, _PP), family, None, c.byref(handle))
        if status:
            self._check("GdipGetGenericFontFamilySansSerif", (_PP,), c.byref(handle))
        try:
            yield handle
        finally:
            self._status("GdipDeleteFontFamily", (_P,), handle)

    def outline(self, item):
        style = int(item.bold) | (int(item.italic) << 1)
        with (self._font(item.family) as font,
              self._object("GdipCreatePath", "GdipDeletePath", (_I,), 1) as path,
              self._object("GdipStringFormatGetGenericTypographic", "GdipDeleteStringFormat") as formatting):
            ascent, em_height = c.c_ushort(), c.c_ushort()
            metric_types = (_P, _I, c.POINTER(c.c_ushort))
            self._check("GdipGetCellAscent", metric_types, font, style, c.byref(ascent))
            self._check("GdipGetEmHeight", metric_types, font, style, c.byref(em_height))
            rect = _Rect(0, -item.size * ascent.value / em_height.value, 0, 0)
            self._check("GdipAddPathString", (_P, _W, _I, _P, _I, _F, c.POINTER(_Rect), _P),
                        path, item.text, -1, font, style, item.size, c.byref(rect), formatting)
            count = _I()
            self._check("GdipGetPointCount", (_P, c.POINTER(_I)), path, c.byref(count))
            if not count.value:
                return ()
            points = (_Point * count.value)()
            kinds = (c.c_ubyte * count.value)()
            self._check("GdipGetPathPoints", (_P, c.POINTER(_Point), _I), path, points, count.value)
            self._check("GdipGetPathTypes", (_P, c.POINTER(c.c_ubyte), _I), path, kinds, count.value)
        result = []
        i = 0
        while i < len(points):
            kind = kinds[i] & 7
            size = 3 if kind == 3 else 1
            result.append(({0: "M", 1: "L", 3: "C"}[kind],
                           tuple(coord for p in points[i:i + size] for coord in (p.x, p.y))))
            i += size
            if kinds[i - 1] & 128:
                result.append(("Z", ()))
        return result

    @staticmethod
    def _argb(color):
        red, green, blue = rgb(color)
        return 0xff000000 | red << 16 | green << 8 | blue

    def _paint(self, graphics, item):
        points, kinds = [], []
        for verb, coords in item.operations:
            if verb == "Z":
                kinds[-1] |= 128
            else:
                pairs = tuple(zip(coords[::2], coords[1::2], strict=True))
                points.extend(pairs)
                kinds.extend(({"M": 0, "L": 1, "C": 3}[verb],) * len(pairs))
        if not points:
            return
        coords = (_Point * len(points))(*(_Point(x, y) for x, y in points))
        types = (c.c_ubyte * len(kinds))(*kinds)
        with self._object("GdipCreatePath2", "GdipDeletePath",
                          (c.POINTER(_Point), c.POINTER(c.c_ubyte), _I, _I), coords, types, len(points), 1) as path:
            if item.fill:
                with self._object("GdipCreateSolidFill", "GdipDeleteBrush", (_U,), self._argb(item.fill)) as brush:
                    self._check("GdipFillPath", (_P, _P, _P), graphics, brush, path)
            if item.stroke:
                with self._object("GdipCreatePen1", "GdipDeletePen", (_U, _F, _I),
                                  self._argb(item.stroke), item.width, _UNIT_PIXEL) as pen:
                    self._check("GdipSetPenLineJoin", (_P, _I), pen, 2)
                    if item.dash:
                        intervals = (_F * len(item.dash))(*(value / item.width for value in item.dash))
                        self._check("GdipSetPenDashArray", (_P, _PF, _I), pen, intervals, len(intervals))
                    self._check("GdipDrawPath", (_P, _P, _P), graphics, pen, path)

    def raster(self, figure, shapes, options, path):
        width, height = options.pixel_size()
        # PixelFormat32bppPARGB provides a premultiplied surface for antialiasing.
        with self._object("GdipCreateBitmapFromScan0", "GdipDisposeImage", (_I, _I, _I, _I, _P),
                          width, height, 0, 0x000E200B, None) as image:
            self._check("GdipBitmapSetResolution", (_P, _F, _F), image, options.dpi, options.dpi)
            with self._object("GdipGetImageGraphicsContext", "GdipDeleteGraphics", (_P,), image) as graphics:
                self._check("GdipSetPageUnit", (_P, _I), graphics, _UNIT_PIXEL)
                self._check("GdipSetSmoothingMode", (_P, _I), graphics, 4)
                self._check("GdipGraphicsClear", (_P, _U), graphics, 0xffffffff)
                self._check("GdipScaleWorldTransform", (_P, _F, _F, _I),
                            graphics, width / figure.width, height / figure.height, 0)
                for item in shapes:
                    self._paint(graphics, item)
            if options.format is PlotExportFormat.JPG:
                quality = _U(options.jpeg_quality)
                parameters = _Parameters(1, (_Parameter * 1)(
                    _Parameter(_JPEG_QUALITY, 1, 4, c.cast(c.pointer(quality), _P)),
                ))
                codec, settings = _JPEG, c.byref(parameters)
            else:
                codec, settings = _PNG, None
            self._check("GdipSaveImageToFile", (_P, _W, c.POINTER(_Guid), _P),
                        image, str(path), c.byref(codec), settings)
