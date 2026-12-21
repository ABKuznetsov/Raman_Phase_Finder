"""Check an existing runtime cheaply and exec the native IR/Raman window."""
from __future__ import annotations

import argparse
from collections.abc import Sequence
from importlib.util import find_spec
import os
from pathlib import Path
import sys


NEEDS_SETUP = 75
CORE_MODULES = ("numpy", "scipy")
ENTRY_MODULE = "vibrational_finder.apps.finder_gui_release"


def runtime_ready(arguments: Sequence[str] = ()) -> bool:
    if sys.version_info[:2] < (3, 11):
        return False
    if not all(find_spec(name) is not None for name in CORE_MODULES):
        return False
    # Preserve stock setup for a fresh environment with no desktop available.
    # An explicit or saved selection should instead reach the launcher.
    source = str(Path(__file__).resolve().parents[1] / "Vibrational_Finder")
    if source not in sys.path:
        sys.path.insert(0, source)
    toolkit = str(Path(__file__).resolve().parent)
    if toolkit not in sys.path:
        sys.path.insert(0, toolkit)
    from runtime_candidates import project_config
    from vibrational_finder.runtime_compat import satisfies
    if not satisfies(sys.version.split()[0], project_config(Path(source).parent)["project"]["requires-python"]):
        return False
    from vibrational_finder.apps.frontend_startup import (
        FRONTEND_ENV, available_frontends, read_frontend_preference,
    )

    flags = {"-h", "--help", "--frontend", "--list-frontends", "--set-frontend", "--choose-frontend"}
    for argument in arguments:
        if argument == "--":
            break
        if argument.partition("=")[0] in flags:
            return True
    return bool(os.environ.get(FRONTEND_ENV, "").strip() or read_frontend_preference() or available_frontends())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, add_help=False, allow_abbrev=False)
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--data-root", type=Path)
    parser.add_argument("--logs-root", type=Path)
    args, arguments = parser.parse_known_args()
    if not runtime_ready(arguments):
        return NEEDS_SETUP
    if args.probe:
        return 0
    if not args.data_root or not args.logs_root:
        parser.error("--data-root and --logs-root are required")

    root = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    data = Path(env.get("IR_RAMAN_DATA_DIR") or args.data_root)
    logs = Path(env.get("IR_RAMAN_LOG_DIR") or args.logs_root)
    data.mkdir(parents=True, exist_ok=True)
    logs.mkdir(parents=True, exist_ok=True)
    env.update(PYTHONDONTWRITEBYTECODE="1", IR_RAMAN_DATA_DIR=str(data), IR_RAMAN_LOG_DIR=str(logs))
    env.setdefault("IR_RAMAN_PHASE_FINDER_CACHE_DIR", str(data / "cache"))
    env.setdefault("MPLCONFIGDIR", str(data.parent / "matplotlib"))
    env.setdefault("QT_MAC_WANTS_LAYER", "1")
    env.setdefault("IR_RAMAN_CHECK_UPDATES", "1")
    sources = str(root / "Vibrational_Finder")
    env["PYTHONPATH"] = sources + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env.pop("IR_RAMAN_PHASE_FINDER_PREPARED_FILE", None)
    env.pop("IR_RAMAN_PHASE_FINDER_SHOW_SIGNAL_FILE", None)
    os.execve(sys.executable, [sys.executable, "-m", ENTRY_MODULE, *arguments], env)


if __name__ == "__main__":
    raise SystemExit(main())
