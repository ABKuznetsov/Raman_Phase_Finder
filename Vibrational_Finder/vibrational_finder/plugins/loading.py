"""Shared plugin loading events. No GUI imports or calls into widgets."""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from typing import Callable, Literal


@dataclass(frozen=True, slots=True)
class PluginLoadEvent:
    plugin_id: str
    version: str
    name: str
    index: int
    total: int
    status: Literal["loading", "ready", "failed", "fallback", "skipped"] = "loading"
    error: str = ""

    @property
    def label(self):
        return self.name if self.version in self.name else f"{self.name} · {self.version}"

    @property
    def completed(self):
        return self.index - int(self.status == "loading")

    @property
    def line(self):
        return f"{self.index} / {self.total}    {self.label}"


def loading_title():
    from vibrational_finder.interface_model.language import tr
    return "Загрузка плагинов" if tr("File") == "Файл" else "Loading plugins"


LoadObserver = Callable[[PluginLoadEvent], None]
load_observer: ContextVar[LoadObserver | None] = ContextVar("raman_plugin_progress", default=None)
