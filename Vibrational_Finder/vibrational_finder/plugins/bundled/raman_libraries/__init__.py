"""Optional local Raman collections. Registering them never downloads data."""
from importlib import import_module

from vibrational_finder.plugins import Contribution, Plugin, SOURCE


def _library(key, label, adapter, website, description):
    module, cls = adapter.split(":")

    def open_library():
        return getattr(import_module("." + module, __name__), cls)()

    return Contribution(SOURCE, key, label, open_library, {
        "website": website, "cache_subdir": key, "description": description,
    })


PLUGIN = Plugin("raman-libraries", "1.0.0", (
    _library("wurm", "WURM", "wurm_source:WurmSource", "https://www.wurm.info/index.php?id=2",
             "Calculated mineral modes and relative powder activities. WURM, CC BY-NC-SA 3.0."),
    _library("oulu_crd", "Oulu CRD", "oulu_source:OuluRamanSource",
             "https://archive.materialscloud.org/records/0m9r0-g3486",
             "Calculated Raman-active frequencies for crystalline materials. Oulu, CC BY 4.0."),
    _library("openspecy", "OpenSpecy", "openspecy_source:OpenSpecyLibrarySource",
             "https://www.openspecy.org/",
             "Raman spectra of polymers and other materials. Infrared spectra are excluded."),
))
