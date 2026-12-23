"""Shared desktop preferences. Opening the dialog never loads another GUI toolkit."""
from dataclasses import asdict, dataclass
from pathlib import Path

from vibrational_finder.core.app_paths import host_root
from vibrational_finder.core.app_paths import sci_runtime_root
from vibrational_finder.interface_model import language
from . import frontend_startup as startup


MIN_SCALE, MAX_SCALE = 75, 150
SCALE_LABELS = {"text": "Font size", "buttons": "Buttons and icons", "tables": "Table font"}
RESTART = "The desktop interface changes on the next launch."
SETUP = "Qt needs additional components. Raman checks them at the next launch."
SAVE_AND_RESTART = "Save your project and restart Raman to switch to {shell}."
QT_SETUP_AFTER_RESTART = "If Qt libraries are missing, Raman will offer to install them at the next launch."


@dataclass(frozen=True)
class Scale:
    text: int = 100
    buttons: int = 100
    tables: int = 100

    def __post_init__(self):
        if not all(type(v) is int and MIN_SCALE <= v <= MAX_SCALE for v in (self.text, self.buttons, self.tables)):
            raise ValueError(language.tr("Invalid interface scale."))

    def pixels(self, key: str, base: int) -> int:
        return max(1, round(base * getattr(self, key) / 100))


def read_scale() -> Scale:
    try:
        raw = startup.desktop_preferences().get("interface_scale", {})
        return Scale(**raw)
    except (OSError, ValueError, TypeError, RecursionError):
        return Scale()


class InterfaceSettings:
    def __init__(self):
        self.scale = read_scale()
        self.refresh_language()
        # The portable launcher can prepare a separate Qt interpreter on demand.
        installed = startup.available_frontends()
        names = list(installed)
        if (host_root() / "toolkit/raman_bootstrap.py").is_file():
            for key in ("tkinter", "qt"):
                if key not in names:
                    names.append(key)
        self.frontends = {key: {"qt": "Raman · Qt", "tkinter": "Raman · Tk"}.get(key, key) for key in names}
        self.needs_qt = "qt" not in installed
        saved = startup.read_frontend_preference()
        self.frontend = saved if saved in names else startup.current_frontend()
        if self.frontend not in names:
            self.frontend = names[0]

    def refresh_language(self):
        plugin = language.language_plugin()
        self.russian = plugin.enabled
        self.languages = {"English": False}
        if plugin.installed or plugin.enabled:
            self.languages["Русский"] = True

    def note(self, frontend):
        return language.tr(SETUP if self.needs_qt and frontend == "qt" else RESTART)

    def save(self, frontend: str, russian: bool, scale: Scale) -> str:
        if frontend not in self.frontends or not isinstance(scale, Scale):
            raise ValueError("Invalid desktop preferences.")
        shell_changed = frontend != self.frontend
        data = startup.desktop_preferences()
        items = data.get("components", ["qt"] if data.get("frontend") == "qt" else [])
        if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
            raise ValueError("Invalid desktop components.")
        components = set(items)
        if shell_changed:
            data["frontend"] = frontend
            components.discard("qt")
            if frontend == "qt":
                components.add("qt")
        if russian != self.russian:
            messages = language.load_messages(language.ROOT, sci_runtime_root()) if russian else {}
            components.discard("ru")
            if russian:
                components.add("ru")
        if shell_changed or russian != self.russian:
            data["components"] = sorted(components)
        data["interface_scale"] = asdict(scale)
        startup._write_preferences(startup._frontend_preference_path(), data)
        if russian != self.russian:
            language._apply(messages, persist=False)
        self.frontend, self.russian, self.scale = frontend, russian, scale
        if not shell_changed or frontend == startup.current_frontend():
            return ""
        notice = language.tr(SAVE_AND_RESTART).format(shell=self.frontends[frontend])
        if frontend == startup.QT_FRONTEND:
            notice += "\n\n" + language.tr(QT_SETUP_AFTER_RESTART)
        return notice
