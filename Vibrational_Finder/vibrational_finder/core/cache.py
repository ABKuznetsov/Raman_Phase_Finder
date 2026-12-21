from __future__ import annotations

import os
from pathlib import Path
import sys

from vibrational_finder.core.app_paths import app_data_root


def app_cache_dir(app_name: str = "ir_raman_analysis_toolkit", *, create: bool = True) -> Path:
    configured = os.environ.get("IR_RAMAN_PHASE_FINDER_CACHE_DIR")
    if configured:
        root = Path(configured)
    elif os.name == "nt" or sys.platform == "darwin" or os.environ.get("IR_RAMAN_DATA_DIR"):
        root = app_data_root() / "cache"
    else:
        root = Path.home() / ".cache" / app_name
    if create:
        root.mkdir(parents=True, exist_ok=True)
    return root
