from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import zipfile
from collections import OrderedDict
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import cast

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.core.models import SignalKind, SignalTrace
from vibrational_finder.io import project_sqlite
from vibrational_finder.io.project_codec import decode_project_state
from vibrational_finder.io.scientific_artifact_codec import SCIENTIFIC_ASSET_KINDS
from vibrational_finder.project_state import VibrationalProjectState
from vibrational_finder.raman_product import require_raman_project


PORTABLE_PROJECT_SUFFIX = ".rpff"
PROJECT_SUFFIXES = (PORTABLE_PROJECT_SUFFIX, ".scp")
PORTABLE_MANIFEST_NAME = "project.json"
PROJECT_FORMAT = "raman-phase-finder-project"
PROJECT_SCHEMA_VERSION = project_sqlite.VERSION
_LEGACY_VERSION = 2
MAX_ARCHIVE_MEMBERS = 10_000
MAX_MEMBER_UNCOMPRESSED_BYTES = 256 * 1024 * 1024
MAX_TOTAL_UNCOMPRESSED_BYTES = 2 * 1024 * 1024 * 1024
_MATERIALIZED_MEMBER = re.compile(r"spectra/processed/[A-Za-z0-9._-]{1,64}-([0-9a-f]{64})\.json")
_SCIENTIFIC_MEMBER = re.compile(
    r"artifacts/(" + "|".join(map(re.escape, SCIENTIFIC_ASSET_KINDS)) + r")-([0-9a-f]{64})\.json",
)
_MAX_SCIENTIFIC_ASSET_BYTES = 64 * 1024 * 1024


class _ZipAssetReader:
    def __init__(self, archive: zipfile.ZipFile) -> None:
        self.archive = archive
        self._references: OrderedDict[tuple[str, type[SignalTrace]], SignalTrace] = OrderedDict()

    def load_scientific_asset(self, kind: str, member: str) -> bytes:
        checkpoint()
        name = _SCIENTIFIC_MEMBER.fullmatch(member)
        if name is None or name[1] != kind:
            raise ValueError("Scientific artifacts must use generated assets of the matching kind.")
        try:
            info = self.archive.getinfo(member)
        except KeyError as exc:
            raise ValueError(f"Missing scientific artifact asset: {member}") from exc
        if not 0 < info.file_size <= _MAX_SCIENTIFIC_ASSET_BYTES:
            raise ValueError(f"Invalid or oversized scientific artifact asset: {member}")
        payload = self.archive.read(info)
        if hashlib.sha256(payload).hexdigest() != name[2]:
            raise ValueError(f"Scientific artifact asset digest does not match: {member}")
        return payload

    def load_trace(
        self, member: str, cls: type[SignalTrace], *, materialized_role: str | None = None,
        materialized_kind: str = "background",
    ) -> SignalTrace:
        checkpoint()
        _validate_member_path(member, ("spectra/observed/", "spectra/processed/", "references/"))
        generated = _MATERIALIZED_MEMBER.fullmatch(member) if materialized_role is not None else None
        if materialized_role is not None and generated is None:
            raise ValueError(f"Materialized {materialized_kind} must use generated processed assets: {member}")
        key = (member, cls)
        if key in self._references:
            self._references.move_to_end(key)
            reference = self._references[key]
            return replace(reference, x=reference.x.copy(), y=reference.y.copy())
        try:
            info = self.archive.getinfo(member)
            payload = self.archive.read(info)
        except KeyError as exc:
            raise ValueError(f"RPFF project is missing required asset: {member}") from exc
        if generated is not None and hashlib.sha256(payload).hexdigest() != generated[1]:
            raise ValueError(f"Materialized {materialized_kind} asset digest does not match: {member}")
        data = json.loads(payload.decode("utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError(f"RPFF trace asset must contain an object: {member}")
        if materialized_role is not None and (
            data.get("kind") != SignalKind.RAMAN.value
            or data.get("name") != f"materialized-{materialized_kind}-{materialized_role}"
            or data.get("source_path") != ""
            or any(not isinstance(data.get(unit), str) for unit in ("x_unit", "y_unit"))
            or any(not isinstance(data.get(axis), list) or any(type(item) not in (int, float) for item in data[axis])
                   for axis in ("x", "y"))
        ):
            raise ValueError(f"Invalid materialized {materialized_kind} trace asset: {member}")
        try:
            kind = SignalKind(str(data.get("kind", SignalKind.UNKNOWN.value)))
        except ValueError as exc:
            raise ValueError(f"RPFF trace asset has an invalid signal kind: {member}") from exc
        if kind == SignalKind.FTIR:
            raise ValueError("An RPFF project cannot contain infrared traces.")
        try:
            trace = cls(
                x=[float(item) for item in cast(list[object], data.get("x", []))],
                y=[float(item) for item in cast(list[object], data.get("y", []))],
                kind=kind,
                name=str(data.get("name", "")),
                source_path=str(data.get("source_path", "")),
                x_unit=str(data.get("x_unit", "cm-1")),
                y_unit=str(data.get("y_unit", "a.u.")),
            )
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"RPFF trace asset contains invalid values: {member}") from exc
        if member.startswith("references/") and info.file_size <= 1024 * 1024:
            self._references[key] = trace
            if len(self._references) > 16:
                self._references.popitem(last=False)
            return replace(trace, x=trace.x.copy(), y=trace.y.copy())
        return trace


def _validate_member_path(member: str, allowed_prefixes: tuple[str, ...]) -> PurePosixPath:
    raw_parts = member.split("/")
    member_path = PurePosixPath(member)
    if (
        not any(member.startswith(prefix) for prefix in allowed_prefixes)
        or "\\" in member
        or ":" in member
        or any(part in {"", ".", ".."} for part in raw_parts)
        or member_path.is_absolute()
        or not member_path.parts
    ):
        raise ValueError(f"Unsafe file path in RPFF project: {member}")
    return member_path


def _target_path(path: str | Path) -> Path:
    target = Path(path)
    if target.suffix.lower() not in PROJECT_SUFFIXES:
        target = Path(f"{target}{PORTABLE_PROJECT_SUFFIX}")
    return target


def _validate_archive(archive: zipfile.ZipFile) -> None:
    members = archive.infolist()
    if len(members) > MAX_ARCHIVE_MEMBERS:
        raise ValueError(
            f"RPFF project contains too many members: {len(members)}; limit is {MAX_ARCHIVE_MEMBERS}."
        )
    names: set[str] = set()
    total_size = 0
    for info in members:
        if info.filename in names:
            raise ValueError(f"RPFF project contains duplicate archive member: {info.filename}")
        names.add(info.filename)
        if info.file_size > MAX_MEMBER_UNCOMPRESSED_BYTES:
            raise ValueError(
                f"RPFF project member exceeds the uncompressed size limit: {info.filename}"
            )
        total_size += info.file_size
        if total_size > MAX_TOTAL_UNCOMPRESSED_BYTES:
            raise ValueError("RPFF project exceeds the total uncompressed size limit.")


def save_project(state: VibrationalProjectState, path: str | Path, *, overwrite: bool = True) -> Path:
    """Save a new standalone file or commit changes to the opened generation."""
    require_raman_project(state)
    target = _target_path(path).absolute()
    target.parent.mkdir(parents=True, exist_ok=True)
    checkpoint()
    if target.suffix.lower() == ".scp":
        from .core_project import store
        if target.exists() and not overwrite:
            raise FileExistsError(target)
        token = store(state, target)
    elif target.exists():
        if not overwrite:
            raise FileExistsError(target)
        if state._legacy_archive:
            raise ValueError("Choose a new file name.")
        token = project_sqlite.store(state, target, new=False)
    else:
        descriptor, name = tempfile.mkstemp(prefix=f".{target.stem}.", suffix=".tmp", dir=target.parent)
        os.close(descriptor)
        temporary = Path(name)
        try:
            project_sqlite.initialize(temporary)
            token = project_sqlite.store(state, temporary, new=True)
            checkpoint()
            # Publish atomically without overwriting a file created in the meantime.
            if os.name == "nt":
                os.rename(temporary, target)  # Windows rename fails if the destination exists.
            else:
                os.link(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
    if target.suffix.lower() != ".scp":
        state._scp_session = None
    state._file_token = token
    state._legacy_archive = False
    if state.plugin_data:
        from .plugin_assets import rebind
        state.plugin_data = rebind(state.plugin_data, target)
    state.maps = project_sqlite.bind_saved_maps(state.maps, target)
    project_sqlite.rebind_axes(state, target)
    return target


def load_project(path: str | Path, *, revision: int | None = None, lazy: bool = False) -> VibrationalProjectState:
    """Load a portable snapshot. Desktop lazy mode needs the file until the document closes."""
    checkpoint()
    source = Path(path).absolute()
    if source.suffix.lower() not in PROJECT_SUFFIXES:
        raise ValueError("Raman Phase Finder opens only .rpff or .scp projects.")
    with source.open("rb") as stream:
        legacy = stream.read(4) == b"PK\x03\x04"
    if legacy and revision is None:
        state = _load_legacy(source)
        state._legacy_archive = True
        return state
    return project_sqlite.load(source, revision=revision, lazy=lazy)


def _load_legacy(source: Path) -> VibrationalProjectState:
    """Keep the original ZIP intact. Its next save requires a new file."""
    try:
        with zipfile.ZipFile(source, mode="r") as archive:
            _validate_archive(archive)
            try:
                manifest = json.loads(archive.read(PORTABLE_MANIFEST_NAME).decode("utf-8-sig"))
            except KeyError as exc:
                raise ValueError(f"RPFF project does not contain {PORTABLE_MANIFEST_NAME}.") from exc
            if not isinstance(manifest, dict):
                raise ValueError("RPFF project manifest must contain an object.")
            if manifest.get("format") != PROJECT_FORMAT:
                raise ValueError("This is not a Raman Phase Finder project. Renaming a project does not convert it.")
            version = manifest.get("schema_version")
            if type(version) is not int or version != _LEGACY_VERSION:
                raise ValueError(f"Unsupported RPFF schema version: {version!r}. Expected {_LEGACY_VERSION}.")
            checkpoint()
            state = decode_project_state(manifest, _ZipAssetReader(archive))
            require_raman_project(state)
            return state
    except zipfile.BadZipFile as exc:
        raise ValueError("This is not a valid Raman Phase Finder (.rpff) project archive.") from exc
