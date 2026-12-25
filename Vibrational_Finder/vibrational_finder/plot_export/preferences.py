"""Per-user publication settings shared by both desktop renderers."""

from dataclasses import asdict
import json

from vibrational_finder.component_store import atomic
from vibrational_finder.core.app_paths import app_data_root
from .options import PlotExportFormat, PlotExportOptions


EXPORT_DEFAULT = PlotExportOptions(PlotExportFormat.SVG, 180., 120.)


def read_publication_preferences() -> tuple[PlotExportOptions | None, str]:
    path = app_data_root() / "figure-export.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        options = PlotExportOptions(**data["options"])
        directory = data.get("directory", "")
        return options, directory if isinstance(directory, str) else ""
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None, ""


def label_language():
    try:
        data = json.loads((app_data_root() / "figure-export.json").read_text(encoding="utf-8"))
        language = data.get("label_language")
        if language in ("ru", "en"):
            return language
    except (OSError, ValueError, RecursionError, AttributeError):
        pass
    return "plot"


_CAPTIONS = {"Raman shift": "Рамановский сдвиг", "Intensity": "Интенсивность",
             "Relative intensity": "Относительная интенсивность", "Wavenumber": "Волновое число",
             "Wavelength": "Длина волны", "Scattered wavelength": "Длина волны рассеянного света"}


def export_caption(text, language):
    """Translate only standard axis names. Callers skip user-defined axis labels."""
    if language == "ru":
        return _CAPTIONS.get(text, text)
    if language == "en":
        return next((en for en, ru in _CAPTIONS.items() if ru == text), text)
    return text


def save_publication_preferences(options: PlotExportOptions, directory, *, language=None) -> None:
    path = app_data_root() / "figure-export.json"
    data = {"options": asdict(options), "directory": str(directory), "label_language": language or label_language()}
    atomic(path, json.dumps(data, ensure_ascii=False).encode("utf-8"))
