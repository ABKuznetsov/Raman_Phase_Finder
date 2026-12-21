"""Load the verified, application-local Scientific Core wheel on demand."""

from functools import lru_cache
from hashlib import file_digest
from importlib import import_module
from pathlib import Path
import sys
import os
import json

from .app_paths import host_root


CORE_VERSION = "0.2.1b5"
_WHEEL_NAME = f"scientific_core-{CORE_VERSION}-py3-none-any.whl"
_WHEEL_SHA256 = "c51ec221c0f4bb984ad430c0d2ac4dc333739dbeadf88181beb8e5ac9fb812e0"


if os.environ.get("RAMAN_BUNDLED_CORE"):
    CORE_VERSION, _WHEEL_SHA256 = json.loads(os.environ["RAMAN_BUNDLED_CORE"])
    _WHEEL_NAME = f"scientific_core-{CORE_VERSION}-py3-none-any.whl"
BUNDLED_CORE = CORE_VERSION
BUNDLED_DIGEST = _WHEEL_SHA256
_WHEEL = host_root() / "Vibrational_Finder/vibrational_finder/resources" / _WHEEL_NAME
if not os.environ.get("RAMAN_HOST_ROOT"):
    _WHEEL = Path(__file__).resolve().parents[1] / "resources" / _WHEEL_NAME
if os.environ.get("RAMAN_CORE_PIN"):
    _path, CORE_VERSION, _WHEEL_SHA256 = json.loads(os.environ["RAMAN_CORE_PIN"])
    _WHEEL = Path(_path)


@lru_cache(maxsize=1)
def require_scientific_core() -> None:
    """Load SDK v1 from Finder's own pin, never from an ambient install."""
    wheel = _WHEEL
    try:
        with wheel.open("rb") as stream:
            digest = file_digest(stream, "sha256").hexdigest()
    except OSError as exc:
        raise ValueError(f"Raman's Scientific Core {CORE_VERSION} is missing or unreadable.") from exc
    if digest != _WHEEL_SHA256:
        raise ValueError("Raman's Scientific Core failed its SHA-256 integrity check.")

    def check_origin(module) -> None:
        origin = getattr(module, "__file__", None)
        if origin is None or not Path(origin).resolve().is_relative_to(wheel):
            raise ValueError("A different Scientific Core is already loaded in this interpreter.")

    current = sys.modules.get("scientific_core")
    if current is None:
        wheel_path = str(wheel)
        sys.path.insert(0, wheel_path)
        try:
            current = import_module("scientific_core")
        finally:
            sys.path.remove(wheel_path)
    check_origin(current)
    sdk = import_module("scientific_core.sdk")
    check_origin(sdk)
    if sdk.API_VERSION != 1:
        raise ValueError("Raman requires the bundled Scientific Core SDK v1.")
