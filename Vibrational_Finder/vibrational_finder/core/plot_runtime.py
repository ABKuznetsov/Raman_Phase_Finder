"""Screen-only sampling and frame pacing shared by the two frontends."""

from dataclasses import dataclass
from math import ceil, isfinite
from time import perf_counter

from .scientific_core_runtime import require_scientific_core
from .task_runtime import resource_host


def frame_rate_text(rates):
    """Only report prepared frames. Desktop canvas APIs do not confirm presentation."""
    if rates is None:
        return ""
    hz = rates.display_max_fps
    display = f"{hz:g} Hz  ·  " if hz else ""
    return f"{display}{rates.rendered_fps:.0f} FPS"


@dataclass(frozen=True)
class MotionWindow:
    """Extra half-view on either side, with the same sampling density and all Y values."""

    left: float
    right: float
    pixels: int

    @classmethod
    def around(cls, lo, hi, pixels):
        margin = (hi - lo) / 2
        return cls(lo - margin, hi + margin, 2 * pixels)

    def covers(self, lo, hi, pixels):
        # Refresh after zooming in, even if the old window still covers both edges.
        return (self.pixels == 2 * pixels and self.left <= lo and hi <= self.right
                and 3 * (hi - lo) >= self.right - self.left)


class ScreenSeries:
    """Keep the original coordinates and reuse Core's extrema and window cache."""

    def __init__(self, x, y):
        require_scientific_core()
        from scientific_core.data import TimeSeries

        self.series = TimeSeries(x, {"y": y}, cache_points=16_384)

    def visible(self, lo, hi, pixels):
        width = max(1, int(pixels))
        window = self.series.window(float(lo), float(hi), width=width if len(self.series.times) > 4 * width else None,
                                    neighbors=True, aggregation="m4")
        return window.curves["y"]


class FrameLoop:
    """One pending callback per canvas. The frontend owns all event-loop calls."""

    def __init__(self, draw, schedule, cancel, *, refresh_rate=None, on_rates=None):
        require_scientific_core()
        self._refresh_rate = refresh_rate
        self._on_rates = on_rates
        self._draw, self._schedule, self._cancel = draw, schedule, cancel
        self._timer = None
        self._idling = False
        self._closed = False
        self._reporting = False
        self._bind_display(self._read_hz())

    def _read_hz(self):
        if self._refresh_rate is not None:
            hz = self._refresh_rate()
            if hz is not None and isfinite(hz) and hz > 1:
                return float(hz)
        return None

    def _bind_display(self, hz):
        from scientific_core.sdk import Application

        self.app = Application()
        group = self.app.resources(resource_host())
        self._hz = hz
        if hz is None:
            self.pacer = group.frame_pacer(max_in_flight=1)
        else:
            # set_display can lower the creation goal but cannot raise it.
            try:
                self.pacer = group.frame_pacer(refresh_hz=hz, max_in_flight=1)
            except ValueError:
                # A slow output may be below the SDK's default minimum. Let
                # set_display reconcile its supported range with the device.
                self.pacer = group.frame_pacer(max_in_flight=1)
            self.pacer.set_display(hz)

    def _update_display(self):
        hz = self._read_hz()
        if hz is None or hz == self._hz or self.pacer.in_flight:
            return
        if self._timer is not None:
            self._cancel(self._timer)
            self._timer = None
        self._idling = False
        self._clear_rates()
        self.app.close()
        self._bind_display(hz)

    def request(self):
        if self._closed:
            return
        self._update_display()
        if self._idling:
            self._cancel(self._timer)
            self._timer = None
            self._idling = False
        if not self.pacer.effective_hz:
            self.pacer.rates(reset=True)
        self.pacer.request("motion")
        self._schedule_frame()

    def _schedule_frame(self):
        delay = self.pacer.delay_ms
        if delay is not None and self._timer is None:
            self._timer = self._schedule(ceil(delay), self._frame)

    def _frame(self):
        from scientific_core.resources import FrameTiming

        self._timer = None
        ticket = self.pacer.begin()
        if ticket is None:
            self._schedule_frame()
            return
        started = perf_counter()
        try:
            self._draw()
            self.pacer.rendered(ticket)
        finally:
            self.pacer.complete(ticket, FrameTiming(cpu_ms=(perf_counter() - started) * 1000))
            if not self._closed:
                if self._on_rates and self.pacer.rates().elapsed_ms >= 500:
                    self._reporting = True
                    self._on_rates(self.pacer.rates(reset=True))
                self._schedule_frame()
                if self._timer is None:
                    self._idling = True
                    self._timer = self._schedule(120, self._idle)

    def _idle(self):
        self._idling = False
        self._timer = None
        self.pacer.idle()
        self._clear_rates()

    def _clear_rates(self):
        if self._reporting:
            self._reporting = False
            self._on_rates(None)

    def close(self):
        if not self._closed:
            self._closed = True
            if self._timer is not None:
                self._cancel(self._timer)
                self._timer = None
            self.app.close()
