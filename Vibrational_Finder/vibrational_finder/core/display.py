"""Read the active monitor mode for Tk. The SDK owns all frame pacing."""

from functools import cache
import sys
from time import monotonic


if sys.platform == "win32":
    import ctypes as c
    from ctypes import wintypes as w

    class _MonitorInfo(c.Structure):
        _fields_ = [("size", w.DWORD), ("monitor", w.RECT), ("work", w.RECT),
                    ("flags", w.DWORD), ("device", w.WCHAR * 32)]

    class _DisplayMode(c.Structure):
        # DEVMODEW, using the display fields of the printer/display union.
        _fields_ = [
            ("device", w.WCHAR * 32), ("spec", w.WORD), ("driver", w.WORD),
            ("size", w.WORD), ("extra", w.WORD), ("fields", w.DWORD),
            ("position", w.POINT), ("orientation", w.DWORD), ("fixed_output", w.DWORD),
            ("print_options", c.c_short * 5), ("form", w.WCHAR * 32), ("log_pixels", w.WORD),
            ("bits", w.DWORD), ("width", w.DWORD), ("height", w.DWORD),
            ("flags", w.DWORD), ("frequency", w.DWORD), ("remaining", w.DWORD * 8),
        ]


@cache
def _user32():
    api = c.WinDLL("user32.dll")
    api.MonitorFromWindow.argtypes = [w.HWND, w.DWORD]
    api.MonitorFromWindow.restype = w.HANDLE
    api.GetMonitorInfoW.argtypes = [w.HANDLE, c.POINTER(_MonitorInfo)]
    api.EnumDisplaySettingsW.argtypes = [w.LPCWSTR, w.DWORD, c.POINTER(_DisplayMode)]
    return api


def _monitor(hwnd):
    if sys.platform == "win32":
        return _user32().MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
    return None


def _frequency(monitor):
    info = _MonitorInfo(size=c.sizeof(_MonitorInfo))
    mode = _DisplayMode(size=c.sizeof(_DisplayMode))
    if (_user32().GetMonitorInfoW(monitor, c.byref(info))
            and _user32().EnumDisplaySettingsW(info.device, -1, c.byref(mode))
            and mode.frequency > 1):  # 0 and 1 mean an unspecified driver default.
        return float(mode.frequency)
    return None


class WindowRefreshRate:
    """Recheck display settings on monitor changes and once per second during use."""

    def __init__(self, window_id):
        self._window_id = window_id
        self._monitor = None
        self._hz = None
        self._expires = 0.

    def __call__(self):
        try:
            monitor = _monitor(self._window_id())
            if not monitor:
                return None
            now = monotonic()
            if monitor != self._monitor or now >= self._expires:
                self._hz = _frequency(monitor)
                self._monitor = monitor
                self._expires = now + 1.
            return self._hz
        except (OSError, AttributeError):
            return None
