"""Tk-only presentation preferences. Never change launch choices on a theme change."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import NamedTemporaryFile
from tkinter import ttk

from vibrational_finder.core.app_paths import host_root
from vibrational_finder.core.app_paths import app_data_root
from vibrational_finder.apps.interface_settings import Scale


def read_preferences():
    try:
        data = json.loads((app_data_root() / "tk-settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {"theme": "light" if data.get("theme") == "light" else "dark", "grid": data.get("grid") is True}


def save_preferences(theme, grid):
    root = app_data_root()
    root.mkdir(exist_ok=True, parents=True)
    file = NamedTemporaryFile(mode="w", encoding="utf-8", dir=root, prefix=".tk-settings-", delete=False)
    try:
        with file:
            json.dump({"theme": theme, "grid": grid}, file)
        os.replace(file.name, root / "tk-settings.json")
    finally:
        Path(file.name).unlink(missing_ok=True)


def launch_setup():
    script = host_root() / "toolkit" / "raman_bootstrap.py"
    if not script.is_file():
        raise FileNotFoundError(script)
    env = os.environ.copy()
    for key in ("RAMAN_FRONTEND", "RAMAN_UI_LANGUAGE", "RAMAN_QT_PACKAGE", "PYTHONPATH",
                "IR_RAMAN_PHASE_FINDER_READY_FILE"):
        env.pop(key, None)
    return subprocess.Popen([sys.executable, "-B", str(script), "--configure", "--setup-only"],
                            env=env, stdin=subprocess.DEVNULL)


def apply_theme(root, name, scale=Scale()):
    dark = name == "dark"
    if dark:
        bg, panel, edge, text, muted, selected, header, button, hover, outline = (
            "#050102", "#080203", "#241018", "#f7e6eb", "#cba0ad",
            "#251017", "#18090d", "#251017", "#351522", "#4a2230")
    else:
        bg, panel, edge, text, muted, selected, header, button, hover, outline = (
            "#fff5f7", "#ffffff", "#efd4dc", "#522636", "#8c6070",
            "#f7e3e7", "#fff0f3", "#ffffff", "#ffe8ef", "#d7a6b6")
    root.configure(background=bg)
    if sys.platform == "win32":
        import ctypes
        try:
            # Apply the same theme to this window's non-client title bar.
            mode = ctypes.c_int(dark)
            hwnd = ctypes.windll.user32.GetAncestor(ctypes.c_void_p(root.winfo_id()), 2)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), 20, ctypes.byref(mode), 4)
        except (AttributeError, OSError):
            pass
    style = ttk.Style(root)
    if style.theme_use() != "clam":
        style.theme_use("clam")
    from tkinter.font import nametofont
    family = "Segoe UI" if sys.platform == "win32" else nametofont("TkDefaultFont", root=root).actual("family")
    font = (family, -scale.pixels("text", 12))
    table_font = (family, -scale.pixels("tables", 12))
    def padding(x, y):
        return scale.pixels("buttons", x), scale.pixels("buttons", y)
    style.configure(".", background=bg, foreground=text, fieldbackground=panel, insertcolor=text,
                    bordercolor=edge, darkcolor=edge, lightcolor=edge, selectbackground=selected,
                    selectforeground=text, font=font, focuscolor="#c8324b")
    style.configure("TButton", background=button, padding=padding(8, 5), borderwidth=1, width=0, relief="flat",
                    bordercolor=outline, lightcolor=button, darkcolor=button)
    style.configure("TMenubutton", background=button, padding=padding(7, 4), width=0, arrowcolor=text)
    style.layout("Menu.TMenubutton", [("Menubutton.padding", {"sticky": "nswe", "children": [
        ("Menubutton.label", {"sticky": "nswe"})]})])
    style.configure("Menu.TMenubutton", background=bg, padding=(12, 8))
    style.map("Menu.TMenubutton", background=[("active", hover)])
    style.configure("Command.TButton", padding=padding(8, 4))
    style.configure("Frame.TFrame", background=panel, relief="solid", borderwidth=1, bordercolor=edge)
    style.configure("Group.TFrame", background=panel, relief="solid", borderwidth=1, bordercolor=outline)
    style.configure("Emphasis.TButton", background="#3b1724" if dark else selected)
    style.configure("TCheckbutton", background=bg, foreground=text, indicatorbackground=panel)
    style.configure("TEntry", fieldbackground=panel, padding=(7, 5))
    style.configure("TSpinbox", fieldbackground=panel, background=panel, arrowcolor=muted, padding=(5, 4))
    style.configure("TCombobox", arrowcolor=muted, background=panel, padding=4)
    style.configure("TScale", background="#c8324b", troughcolor=selected, sliderlength=14, sliderthickness=13)
    for widget in ("TButton", "TCheckbutton", "TRadiobutton", "Treeview.Heading"):
        style.map(widget, background=[("pressed", "#9f2435"), ("selected", "#b32645"), ("active", hover)],
                  foreground=[("disabled", muted), ("selected", "#ffffff"), ("pressed", "#ffffff")])
    style.map("TCombobox", fieldbackground=[("readonly", panel)], foreground=[("readonly", text)])
    root.option_add("*TCombobox*Listbox.background", panel)
    root.option_add("*TCombobox*Listbox.foreground", text)
    style.configure("Treeview", background=panel, fieldbackground=panel, foreground=text, font=table_font,
                    rowheight=scale.pixels("tables", 26),
                    indent=13, borderwidth=1)
    style.configure("Treeview.Heading", foreground=text, background=header, font=table_font, padding=(4, 10), relief="flat")
    style.map("Treeview", background=[("selected", selected)], foreground=[("selected", text)])
    style.configure("TNotebook.Tab", padding=(10, 7), background=bg, foreground=muted, borderwidth=0)
    style.map("TNotebook.Tab", foreground=[("selected", text)], background=[("selected", panel)],
              bordercolor=[("selected", "#c8324b")])
    style.configure("Prototype.TLabel", foreground=text, background=header, padding=(6, 3))
    style.configure("Header.TFrame", background=header)
    style.configure("Muted.TLabel", foreground=muted)
    style.configure("Title.TLabel", foreground=text, font=(*font, "bold"))
    style.configure("Vertical.TScrollbar", background=button, troughcolor=panel, arrowsize=11, arrowcolor=muted)
    style.configure("Sash", sashthickness=6, gripcount=0)
