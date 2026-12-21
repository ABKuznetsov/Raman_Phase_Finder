"""Follow Windows power mode without changing the system or other Core clients."""

import atexit
from functools import lru_cache
import sys
from threading import Lock
from time import monotonic
from uuid import UUID

from .scientific_core_runtime import require_scientific_core


def windows_profile(effective: int | None, scheme: str = "", *, saver: bool = False) -> str:
    """Translate EFFECTIVE_POWER_MODE_V1, falling back to legacy plan GUIDs."""
    if saver or effective in (0, 1):
        return "eco"
    if effective in (3, 4):
        return "performance"
    if effective == 2:
        return "balanced"
    return {
        "a1841308-3541-4fab-bc81-f71556f20b4a": "eco",
        "961cc777-2547-4f9d-8174-7d86181b8a7a": "eco",
        "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c": "performance",
        "e9a42b02-d5df-448d-aa00-03f14749eb61": "performance",
        "ded574b5-45a0-4f42-8737-46345c09c238": "performance",
    }.get(scheme.lower(), "balanced")


class _WindowsPower:
    def __init__(self):
        import ctypes as c

        self.effective = None
        self._next_read = 0.
        self._fallback = "balanced"
        self._power = c.WinDLL("powrprof.dll")
        # V1 tracks energy saver and the slider, ignoring game/VR notifications.
        try:
            register = self._power.PowerRegisterForEffectivePowerModeNotifications
            unregister = self._power.PowerUnregisterFromEffectivePowerModeNotifications
        except AttributeError:
            return
        callback_type = c.WINFUNCTYPE(None, c.c_int, c.c_void_p)
        register.argtypes = [c.c_ulong, callback_type, c.c_void_p, c.POINTER(c.c_void_p)]
        unregister.argtypes = [c.c_void_p]
        self._callback = callback_type(self._changed)
        handle = c.c_void_p()
        if register(1, self._callback, None, c.byref(handle)) == 0:
            # Keep the native callback alive until all pending calls have returned.
            atexit.register(unregister, handle)

    def _changed(self, mode, _context):
        # The OS calls back on its own thread. Never touch the UI or Core here.
        self.effective = mode

    def read(self):
        effective = self.effective
        if effective is not None:
            return windows_profile(effective)
        # Older Windows releases and restricted sessions may deny notifications.
        if monotonic() >= self._next_read:
            self._next_read = monotonic() + 1.
            self._fallback = self._legacy_profile()
        return self._fallback

    def _legacy_profile(self):
        import ctypes as c

        kernel = c.WinDLL("kernel32.dll")
        status = (c.c_ubyte * 12)()  # SYSTEM_POWER_STATUS.SystemStatusFlag is byte 3.
        if kernel.GetSystemPowerStatus(c.byref(status)):
            if status[3] == 1:
                return "eco"
            if status[0] in (0, 1):
                name = "PowerGetUserConfiguredACPowerMode" if status[0] else "PowerGetUserConfiguredDCPowerMode"
                read = getattr(self._power, name, None)
                mode = c.create_string_buffer(16)
                if read and read(c.byref(mode)) == 0 and any(mode.raw):
                    return windows_profile(None, str(UUID(bytes_le=mode.raw)))
        scheme = c.c_void_p()
        if self._power.PowerGetActiveScheme(None, c.byref(scheme)) != 0 or not scheme:
            return "balanced"
        try:
            return windows_profile(None, str(UUID(bytes_le=c.string_at(scheme, 16))))
        finally:
            kernel.LocalFree(scheme)


_lock = Lock()
_windows = None


def system_profile() -> str:
    global _windows
    if sys.platform != "win32":
        return "balanced"
    with _lock:
        try:
            if _windows is None:
                _windows = _WindowsPower()
            return _windows.read()
        except (AttributeError, OSError):
            return "balanced"


@lru_cache(maxsize=1)
def _controller(mode, slots):
    require_scientific_core()
    from scientific_core.resources import Policy
    from scientific_core.resources.policy import Controller

    # Keep one shared scheduling host. Only the local policy changes on a switch.
    return Controller(slots, Policy(mode=mode, fallback_slots=slots))


def batch_slots(slots, usage):
    """Use Core's named policy before applying the shared machine's hard limits."""
    mode = system_profile()
    if usage is not None and usage.low_power:
        mode = "eco"
    with _lock:
        controller = _controller(mode, slots)
        if usage is None:
            return controller.current().slots
        if usage.timestamp is None:
            return min(usage.slot_limit, controller.current().slots)
        from scientific_core.resources import Telemetry

        # MachineBudget already rate-limits changes in available cores. Avoid a
        # second recovery delay for the same change in the local profile.
        sample = Telemetry(timestamp=usage.timestamp, load=usage.load, on_battery=usage.on_battery,
                           low_power=usage.low_power, memory_pressure=usage.memory_pressure,
                           thermal_pressure=usage.thermal_pressure, available_slots=slots)
        return min(usage.slot_limit, controller.sample(lambda: sample).slots)
