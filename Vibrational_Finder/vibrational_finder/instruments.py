"""Per-user Raman instrument presets and per-spectrum acquisition metadata."""
from __future__ import annotations

import json
from dataclasses import dataclass
import re

from .component_store import atomic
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
        self._write(values)

    def _write(self, values):
        atomic(self.path, json.dumps(values, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8"))
        self.items = values


@dataclass(eq=False)
class InstrumentRow:
    name: str = ""
    laser: str = ""
    saved: bool = False


class InstrumentDraft:
    """Stage additions, renames and removals until the settings dialog is saved."""

    def __init__(self):
        self.store = Instruments()
        self.rows = [InstrumentRow(name, self.store.items[name], True)
                     for name in sorted(self.store.items, key=str.casefold)]
        if not self.rows:
            self.add()

    def add(self):
        row = InstrumentRow()
        self.rows.append(row)
        return row

    def changes(self):
        values = {}
        for row in self.rows:
            if not row.saved and not row.name.strip() and not row.laser.strip():
                continue
            fields = acquisition(row.name, row.laser)
            if "instrument" not in fields:
                raise ValueError(INVALID_NAME)
            name = fields["instrument"]
            if name in values:
                raise ValueError("Use a different name for each instrument.")
            values[name] = fields.get("laser_nm", "")
        if values == self.store.items:
            return None
        if self.store._read() != self.store.items:
            raise ValueError("The instrument list changed. Reopen settings.")
        return values

    def commit(self):
        if (values := self.changes()) is not None:
            self.store._write(values)
