"""Raman SDK 1.0.6 presentation action for imported Raman tensors."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import vibrational_finder
from vibrational_finder.plugin_api.artifacts import BandsResult, SpectrumResult
from vibrational_finder.plugin_api.background import SpectrumView
from vibrational_finder.plugin_api.common import BandView
from vibrational_finder.plugin_api.ui import ActionBinding, ActionDescriptor, ActionResult, MenuDescriptor
from vibrational_finder.plugins import Contribution, Plugin

from .project_data import records, save


ID = "raman-publication"
VERSION = "0.1.4"
OPEN = ID + ".open"
MENU = ID + ".menu"
LABEL = "Raman · Spectra from published data"


def show_window(destination, allow_publish, context, saved):
    bootstrap = ("import sys; sys.path[:0] = sys.argv[1:3]; "
                 "from payload.window import main; main(sys.argv[3], sys.argv[4] == '1')")
    application = Path(vibrational_finder.__file__).resolve().parents[1]
    plugin = Path(__file__).resolve().parents[1]
    command = [sys.executable, "-IB", "-c", bootstrap, str(application), str(plugin), str(destination),
               "1" if allow_publish else "0"]
    destination.with_name("project-input.json").write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as child:
        try:
            while child.poll() is None:
                if context.is_cancelled():
                    return False
                try:
                    child.wait(timeout=.2)
                except subprocess.TimeoutExpired:
                    pass
            if child.returncode:
                raise ValueError("Не удалось открыть окно просмотра. Проверьте поддержку Tcl/Tk в окружении Raman.")
            return destination.is_file() and not context.is_cancelled()
        finally:
            if child.poll() is None:
                child.terminate()


class Open:
    def invoke(self, request, context):
        storage = getattr(request, "storage", None)
        with TemporaryDirectory(prefix="raman-published-spectrum-") as tmp:
            output = Path(tmp) / "selection.json"
            saved = records(storage) if storage is not None else []
            if not show_window(output, storage is not None, context, saved) or storage is None:
                return ActionResult()
            if output.stat().st_size > 8*1024**2:
                raise ValueError("Результат превышает допустимый объём.")
            data = json.loads(output.read_bytes())
        parameters = data["parameters"]
        save(storage, data["input"])
        is_spectrum = data["kind"] == "spectrum"
        if is_spectrum:
            storage.publish(data["title"], SpectrumResult(SpectrumView(data["x"], data["y"], "cm⁻¹", "a.u.")),
                            parameters=parameters)
        widths = parameters.get("effective_fwhm_cm1")
        bands = tuple(BandView(position=f, intensity=area, width=widths, mode=label[:128])
                      for f, label, area in data["bands"])
        storage.publish(data["title"] + " · моды", BandsResult(bands, "cm⁻¹", "a.u." if is_spectrum else ""),
                        parameters={**parameters, "band_intensity": "integrated_area" if is_spectrum else "unavailable"})
        return ActionResult(notices=("Спектр и полосы сохранены в проекте." if is_spectrum else
                                     "Положения фононных мод сохранены в проекте.",))


from .panel import contributions

PLUGIN = Plugin(ID, VERSION, (
    *contributions(),
    Contribution("ui.action", OPEN, LABEL, ActionBinding(ActionDescriptor(OPEN, LABEL), Open())),
    Contribution("ui.menu", MENU, LABEL, MenuDescriptor(MENU, "menu.plugins", (OPEN,))),
))
