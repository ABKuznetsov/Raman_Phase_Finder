"""Per-user Raman instrument presets and per-spectrum acquisition metadata."""
from __future__ import annotations

import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from .core.app_paths import app_data_root

LASERS = ("244", "266", "325", "405", "442", "457.9", "488", "514.5", "532", "633", "660", "785", "830", "1064")
INVALID_NAME = "Enter an instrument name of up to 120 characters."
INVALID_LASER = "Enter a positive wavelength in nm (up to 100000), or leave it blank."
INVALID_STORE = "Cannot read the instrument list. The saved file was left unchanged."


def acquisition(instrument="", laser_nm="") -> dict[str, str]:
    if not isinstance(instrument, str) or not instrument.isprintable() or len(instrument.strip()) > 120:
        raise ValueError(INVALID_NAME)
    result = {}
    if name := instrument.strip():
        result["instrument"] = name
    value = str(laser_nm).strip().replace(",", ".")
    if value:
        value = re.sub(r"\s*(nm|нм)$", "", value, flags=re.IGNORECASE)
        if not re.fullmatch(r"[0-9]{1,6}(?:\.[0-9]{1,6})?", value) or not 0 < float(value) <= 100000:
            raise ValueError(INVALID_LASER)
        whole, _, fraction = value.partition(".")
        result["laser_nm"] = (str(int(whole)) + "." + fraction.rstrip("0")).rstrip(".")
    return result


class Instruments:
    """A preset is copied into the project. Later changes affect future imports only."""

    def __init__(self):
        self.path = app_data_root() / "settings" / "instruments.json"
        self.items = self._read()

    def _read(self):
        try:
            values = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(values, dict):
                raise ValueError
            for name, laser in values.items():
                if not name.strip() or not isinstance(laser, str):
                    raise ValueError
                acquisition(name, laser)
            return values
        except FileNotFoundError:
            return {}
        except (ValueError, OSError) as exc:
            raise ValueError(INVALID_STORE) from exc

    def change(self, name, laser=None):
        """Remove by name when laser is None. A blank wavelength is a valid preset."""
        fields = acquisition(name, "" if laser is None else laser)
        if "instrument" not in fields:
            raise ValueError(INVALID_NAME)
        name = fields["instrument"]
        values = self._read()
        if laser is None:
            values.pop(name, None)
        else:
            values[name] = fields.get("laser_nm", "")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", dir=self.path.parent, encoding="utf-8", delete=False) as out:
            temp = Path(out.name)
            try:
                json.dump(values, out, ensure_ascii=False, indent=2, sort_keys=True)
                out.close()
                temp.replace(self.path)
            finally:
                temp.unlink(missing_ok=True)
        self.items = values
