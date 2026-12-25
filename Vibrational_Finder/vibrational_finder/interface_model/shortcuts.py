"""Portable, single-stroke shortcuts for commands in the active desktop contract."""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
import sys

from .commands import Command
from .language import tr
from .menus import MENUS
from vibrational_finder.component_store import atomic
from vibrational_finder.core.app_paths import app_data_root


_PROCESSING = {
    Command.SHOW_PROCESSING: "Alt+P", Command.FIT_PLOT: "Ctrl+0",
    Command.UNDO_PROCESSING: "Alt+Z", Command.REDO_PROCESSING: "Alt+Shift+Z",
    Command.RESET_PROCESSING: "", Command.BAND_SEARCH: "Alt+B",
    Command.IDENTIFY: "Alt+M", Command.NEXT_COMPONENT: "Alt+G",
    Command.SHOW_ACCEPTED: "", Command.PLUGIN_MATCH: "",
}
_MODIFIERS = ("Ctrl", "Alt", "Shift")
_KEYS = {"Return", "Space", "Up", "Down", "Left", "Right", "Home", "End", "PageUp", "PageDown", "Insert"}
_RESERVED = {"Alt+F4", "Ctrl+Alt+Delete", "F11", "Ctrl+Q", "Ctrl+Alt+F"}


@dataclass(frozen=True)
class Shortcut:
    command: Command
    group: str
    label: str
    default: str
    processing: bool


def commands(menus=MENUS):
    items = {}
    for group in menus:
        for entry in group.entries:
            key = entry.command
            if key is None or key in items or key in (Command.INTERFACE_SCALE, Command.FULLSCREEN, Command.EDIT_LAYOUT):
                continue
            default = _PROCESSING.get(key, "Ctrl+" + entry.shortcut if entry.shortcut else "")
            items[key] = Shortcut(key, group.label_key, entry.label_key, default, key in _PROCESSING)
    return tuple(items.values())


def stroke(key, *, ctrl=False, alt=False, shift=False):
    key = {"Enter": "Return", "Prior": "PageUp", "Next": "PageDown", "PgUp": "PageUp",
           "PgDown": "PageDown", "space": "Space", "comma": ",", "KP_Enter": "Return"}.get(key, key)
    if len(key) == 1:
        key = key.upper()
    if key not in _KEYS and not re.fullmatch(r"[A-Z0-9,]|F(?:[1-9]|1[0-2])", key):
        return None
    return "+".join([name for name, flag in zip(_MODIFIERS, (ctrl, alt, shift)) if flag] + [key])


def display(sequence):
    return sequence.replace("Ctrl+", "Cmd+") if sys.platform == "darwin" else sequence


def protect_text_entry(value):
    return bool(value) and ("+" not in value or value.startswith("Shift+") or value in
                            ("Ctrl+Z", "Ctrl+Shift+Z", "Ctrl+Y", "Ctrl+C", "Ctrl+V", "Ctrl+A", "Ctrl+X"))


def validate(items, values):
    used = {}
    for item in items:
        seq = values[item.command]
        if seq == "":
            continue
        if not isinstance(seq, str):
            raise ValueError(tr("Invalid shortcut"))
        *mods, key = seq.split("+")
        if (seq in _RESERVED or stroke(key, ctrl="Ctrl" in mods, alt="Alt" in mods,
                                       shift="Shift" in mods) != seq):
            raise ValueError(tr("Invalid shortcut") + " · " + seq)
        if seq in used:
            raise ValueError(tr("Shortcut conflict") + f" · {display(seq)}\n{tr(used[seq])}\n{tr(item.label)}")
        used[seq] = item.label


def _path():
    return app_data_root() / "shortcuts.json"


def read(items):
    defaults = {item.command: item.default for item in items}
    try:
        stored = json.loads(_path().read_text(encoding="utf-8"))
        if isinstance(stored, dict):
            values = {key: stored.get(key, fallback) for key, fallback in defaults.items()}
            validate(items, values)
            return values
    except (OSError, ValueError, RecursionError):
        pass
    return defaults


def save(items, values):
    validate(items, values)
    atomic(_path(), json.dumps({item.command: values[item.command] for item in items}).encode())
