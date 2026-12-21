"""Exit codes used by both native launchers: preferred / unsuitable / legacy."""
import sys

if sys.version_info[:2] < (3, 11) or sys.maxsize <= 2**32:
    sys.exit(1)

# The optional ramanchada2 importer requires Python below 3.14.
if "--with-formats" in sys.argv and sys.version_info[:2] >= (3, 14):
    sys.exit(1)

import sysconfig
import tomllib
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "Vibrational_Finder"))
from vibrational_finder.runtime_compat import satisfies

with (root / "pyproject.toml").open("rb") as stream:
    supported = tomllib.load(stream)["project"]["requires-python"]
if not satisfies(sys.version.split()[0], supported):
    sys.exit(1)
if sys.platform == "win32" and (sys.getwindowsversion().build < 17763 or sysconfig.get_platform() != "win-amd64"):
    sys.exit(1)
if sysconfig.get_config_var("Py_GIL_DISABLED"):
    sys.exit(1)
try:
    import tkinter
    tkinter.Tcl().eval("info patchlevel")
    if "--tk-only" in sys.argv:
        sys.exit(0)
    import ensurepip
    import ssl
    import venv
except Exception:
    sys.exit(3)
# A ready 3.11/3.12 Sci can bootstrap on any platform. Only a new
# installation needs the preferred Python bundled with the installer.
