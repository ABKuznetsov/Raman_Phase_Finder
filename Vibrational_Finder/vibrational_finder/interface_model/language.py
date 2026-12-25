"""One declarative language component for every desktop. Only bind UI-owned text."""
from __future__ import annotations

from dataclasses import dataclass
from concurrent.futures import Future
import json
import os
import re
from pathlib import Path
from threading import Thread
from weakref import WeakSet
from zipfile import BadZipFile, ZipFile

from vibrational_finder.core.app_paths import host_root
from vibrational_finder.apps.distribution import component
from vibrational_finder.apps.frontend_startup import read_desktop_options, write_language_preference
from vibrational_finder.core.app_paths import sci_runtime_root
from vibrational_finder.metadata import HOST_VERSION

ROOT = host_root()
_ID = "raman.ru"
_listeners = WeakSet()


def load_messages(root: Path, sci: Path, *, acquire=False) -> dict[str, str]:
    if not (root / "toolkit/components.json").is_file():
        from vibrational_finder import _plugin_root
        directory = _plugin_root if root == host_root() else root / "desktop_plugins"
        data = json.loads((directory / "ru/messages.json").read_text(encoding="utf-8"))
    else:
        path = component(root, sci, "ru", acquire=acquire)
        try:
            with ZipFile(path) as archive:
                manifest = json.loads(archive.read("plugin.json"))
                if manifest != {"id": _ID, "slot": "ui.language", "host": HOST_VERSION, "api": 1}:
                    raise ValueError("Incompatible language plugin.")
                data = json.loads(archive.read("messages.json"))
        except (BadZipFile, KeyError) as exc:
            raise ValueError("Invalid language package.") from exc
    if not isinstance(data, dict) or not data or not all(isinstance(v, str) for v in data.values()):
        raise ValueError("Invalid language dictionary.")
    # A newer shell can introduce labels before the pinned language pack is updated.
    fallback = Path(__file__).with_name("ru_fallback.txt")
    if fallback.is_file():
        data = {**json.loads(fallback.read_text(encoding="utf-8")), **data}
    return data


def _initial_messages():
    if os.environ.get("RAMAN_UI_LANGUAGE") == "ru":
        try:
            return load_messages(ROOT, sci_runtime_root())
        except (OSError, ValueError):
            pass  # English must work even when an optional language package is unavailable.
    return {}


_MESSAGES = _initial_messages()


def current_language():
    return "ru" if _MESSAGES else "en"


def tr(text: str, *, context: str = "") -> str:
    if context and (key := f"{context}:{text}") in _MESSAGES:
        return _MESSAGES[key]
    if "\n" in text and text not in _MESSAGES:
        return "\n".join(tr(line) for line in text.split("\n"))
    if text.endswith("…") and text not in _MESSAGES:
        return _MESSAGES.get(text[:-1], text[:-1]) + "…"
    return _MESSAGES.get(text, text)


def status_text(message: str) -> str:
    """Format host job messages without changing the frontend protocol."""
    if match := re.fullmatch(r"(\d+) candidates(?: · (\d+) sources unavailable)?", message):
        summary = tr("{n} candidates").replace("{n}", match[1])
        if match[2]:
            summary += " · " + tr("{n} sources unavailable").replace("{n}", match[2])
        return summary
    if message.startswith("Not a usable observed Raman spectrum: "):
        return tr("Not a usable observed Raman spectrum: {name}").replace("{name}", message.partition(": ")[2])
    if match := re.fullmatch(r"Gain · (\d+) bands left", message):
        return tr("Gain · {n} bands left").replace("{n}", match[1])
    return tr(message)


class _LabelConstructor(type):
    """Keep the original label= keyword, including dataclasses.replace(spec, label=...)."""
    def __call__(cls, *args, **kwargs):
        if "label" in kwargs:
            kwargs["label_key"] = kwargs.pop("label")
        return super().__call__(*args, **kwargs)


class Labelled(metaclass=_LabelConstructor):
    """Keep immutable model keys in English, resolve labels at render time."""
    __slots__ = ()
    label_key: str

    @property
    def label(self) -> str:
        return tr(self.label_key)


def bind(owner, key, render, *, initial=True):
    """Own callbacks on their view; the shared catalog never holds a view alive."""
    if not hasattr(owner, "_language_bindings"):
        owner._language_bindings = {}
        _listeners.add(owner)
    owner._language_bindings[key] = render
    if initial:
        render(owner)
    return owner


def _apply(messages, *, persist):
    global _MESSAGES
    if persist:
        write_language_preference(bool(messages))
    if messages == _MESSAGES:
        return
    _MESSAGES = messages
    for view in list(_listeners):
        for render in tuple(view._language_bindings.values()):
            render(view)


def set_russian(enabled: bool, *, persist=True) -> None:
    messages = load_messages(ROOT, sci_runtime_root()) if enabled else {}
    _apply(messages, persist=persist)


def load_saved_language():
    """Read preferences only from an actual desktop, never during SDK discovery."""
    try:
        set_russian("ru" in (read_desktop_options() or ()), persist=False)
    except (OSError, ValueError):
        set_russian(False, persist=False)


@dataclass(frozen=True)
class LanguagePlugin:
    enabled: bool
    installed: bool
    id: str = _ID
    version: str = HOST_VERSION

    @property
    def name(self):
        return tr("Russian")

    @property
    def status(self):
        return tr("Active" if self.enabled else "Disabled" if self.installed else "Available")

    @property
    def action(self):
        return tr("Disable" if self.enabled else "Enable" if self.installed else "Install and enable")

    @property
    def description(self):
        return self.id + " · " + tr("Russian translation for Qt and Tk. Disable to return to English immediately.")


def language_plugin():
    try:
        load_messages(ROOT, sci_runtime_root())
    except (OSError, ValueError):
        return LanguagePlugin(bool(_MESSAGES), False)
    from vibrational_finder.plugins.github_catalog import desktop_version
    return LanguagePlugin(bool(_MESSAGES), True, version=desktop_version(sci_runtime_root(), "ru"))


def toggle_language(schedule, failed, busy):
    """Only acquiring a missing ZIP may need a network request. Apply on the UI thread."""
    plugin = language_plugin()
    if plugin.enabled or plugin.installed:
        try:
            set_russian(not plugin.enabled)
        except (OSError, ValueError) as exc:
            failed(str(exc))
        return
    result = Future()
    sci = sci_runtime_root()

    def acquire():
        try:
            result.set_result(load_messages(ROOT, sci, acquire=True))
        except Exception as exc:
            result.set_exception(exc)

    def poll():
        if not result.done():
            schedule(50, poll)
            return
        busy(False)
        if result.exception():
            failed(str(result.exception()))
            return
        try:
            _apply(result.result(), persist=True)
        except (OSError, ValueError) as exc:
            failed(str(exc))

    busy(True)
    Thread(target=acquire, daemon=True).start()
    schedule(50, poll)
