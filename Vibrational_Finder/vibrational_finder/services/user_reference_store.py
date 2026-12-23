"""User-owned JSON reference library; the line index is not the source of truth."""
from __future__ import annotations

import json
from pathlib import Path
from threading import RLock
from uuid import uuid4

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.component_store import file_lock
from vibrational_finder.services.reference_card_io import (
    read_reference_card, reference_revision, validate_reference_card, write_json_atomic,
)


_LIBRARY_FORMAT = "vibrational-user-library"
_LOCK = RLock()


class UserReferenceStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.path = root / "user_library.json"
        self._lock_path = root / "user_library.lock"

    def _load(self) -> dict[str, dict]:
        try:
            document = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return {}
        if not isinstance(document, dict) or document.get("format") != _LIBRARY_FORMAT or document.get("version") != 1:
            raise ValueError("Unsupported user library JSON format.")
        entries = document.get("references")
        if not isinstance(entries, list):
            raise ValueError("The user library must contain a references list.")
        records: dict[str, dict] = {}
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or not entry["id"]:
                raise ValueError("A user library entry has no valid ID.")
            if entry["id"] in records:
                raise ValueError(f"Duplicate user library ID: {entry['id']}")
            records[entry["id"]] = validate_reference_card(entry.get("payload"))
        return records

    def _write(self, records: dict[str, dict]) -> None:
        write_json_atomic(self.path, {
            "format": _LIBRARY_FORMAT, "version": 1,
            "references": [{"id": key, "payload": payload} for key, payload in records.items()],
        })

    def _collect(self) -> tuple[dict[str, dict], bool]:
        records = self._load()
        migrated = False
        for path in sorted(self.root.glob("*.vsref")):
            key = str(path.resolve())
            if key in records:
                continue
            try:
                records[key] = read_reference_card(path)
            except (OSError, ValueError):
                continue
            migrated = True
        return records, migrated

    def cards(self, *, migrate: bool = True) -> dict[str, dict]:
        """Read current and legacy cards. Browse-only callers defer migration."""
        with _LOCK:
            records, migrated = self._collect()
            if migrated and migrate:
                with file_lock(self._lock_path):
                    records, migrated = self._collect()
                    if migrated:
                        self._write(records)
            return records

    def save(
        self, payload: dict, *, card_id: str | None = None, migrate: bool = True, expected_revision: str | None = None,
    ) -> str:
        validate_reference_card(payload)
        with _LOCK, file_lock(self._lock_path):
            records = self._collect()[0] if migrate else self._load()
            if card_id is not None and card_id not in records:
                raise ValueError("This reference no longer exists in the user library.")
            if expected_revision is not None and (
                card_id is None or expected_revision != reference_revision(records[card_id])
            ):
                raise ValueError("This reference changed in another editor. Reopen it before saving.")
            identifier = card_id or uuid4().hex
            records[identifier] = payload
            checkpoint()
            self._write(records)
            return identifier
