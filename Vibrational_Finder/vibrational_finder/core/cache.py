from __future__ import annotations

import os
import sys
from pathlib import Path

from vibrational_finder.core.app_paths import app_data_root


def app_cache_dir(app_name: str = "ir_raman_analysis_toolkit", *, create: bool = True) -> Path:
    configured = os.environ.get("IR_RAMAN_PHASE_FINDER_CACHE_DIR")
    if configured:
        root = Path(configured)
    else:
        data = app_data_root()
        root = (data.parent if sys.platform == "darwin" and not os.getenv("IR_RAMAN_DATA_DIR") else data) / "cache"
    if create:
        root.mkdir(parents=True, exist_ok=True)
    return root
