"""Per-user publication settings shared by both desktop renderers."""

from dataclasses import asdict
import json

from vibrational_finder.component_store import atomic
from vibrational_finder.core.app_paths import app_data_root
from .options import PlotExportOptions


def read_publication_preferences() -> tuple[PlotExportOptions | None, str]:
    path = app_data_root() / "figure-export.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        options = PlotExportOptions(**data["options"])
        directory = data.get("directory", "")
        return options, directory if isinstance(directory, str) else ""
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None, ""


def save_publication_preferences(options: PlotExportOptions, directory) -> None:
    path = app_data_root() / "figure-export.json"
    atomic(path, json.dumps({"options": asdict(options), "directory": str(directory)}, ensure_ascii=False).encode("utf-8"))
