"""Shared connections, search choices, and maintenance for spectroscopy sources."""

from __future__ import annotations

from configparser import ConfigParser, Error as ConfigError
from dataclasses import asdict
from hashlib import sha256
from importlib.machinery import PathFinder
import json
import os
from pathlib import Path

from vibrational_finder.cancellation import JobCancelled, checkpoint
from vibrational_finder.component_store import atomic, file_lock
from vibrational_finder.core.app_paths import app_data_root
from vibrational_finder.core.models import SignalKind
from vibrational_finder.metadata import APP_NAME
from vibrational_finder.plugin_api.data import SourceConnection, SourceOperationView, SourceSettingsRow
from vibrational_finder.services.editable_reference import USER_LIBRARY_NAME
from vibrational_finder.services.source_management import SpectroscopySourceManager
from vibrational_finder.services.spectroscopy_source_catalog import ProjectReferenceSource


_BASE_IDS = {USER_LIBRARY_NAME: "user", ProjectReferenceSource.name: "project", "RRUFF": "rruff", "ROD": "rod"}
DESCRIPTIONS = {
    USER_LIBRARY_NAME: "Your measured and literature references, stored in one local JSON library.",
    "RRUFF": "Measured mineral Raman reference spectra.",
    "ROD": "Experimental and calculated Raman spectra from the Raman Open Database.",
    ProjectReferenceSource.name: "References stored in the current project.",
}


def source_id(name):
    return _BASE_IDS.get(name) or f"source_{sha256(name.encode('utf-8')).hexdigest()[:40]}"


def source_category(descriptor):
    if descriptor.plugin_id:
        return "plugin"
    if descriptor.user_managed or descriptor.name == ProjectReferenceSource.name:
        return "user"
    return "builtin"


def normalize_connection(connection, *, check_path=False):
    if not isinstance(connection, SourceConnection) or not isinstance(connection.location, str):
        raise ValueError("Choose a valid source connection.")
    location = connection.location.strip()
    if not location or "\0" in location:
        raise ValueError("Specify a source location.")
    if connection.kind == "rest":
        from vibrational_finder.services.rest_library_source import RestConnection

        fields = dict(connection.fields)
        if len(fields) != len(connection.fields) or "url" in fields:
            raise ValueError("Invalid REST configuration fields.")
        config = RestConnection(url=location, **fields)
        settings = asdict(config)
        settings.pop("url")
        return SourceConnection("rest", config.url, tuple(settings.items()))
    if connection.fields:
        raise ValueError("Only REST sources accept a field mapping.")
    if connection.kind == "json":
        from vibrational_finder.services.remote_catalog_source import catalog_url

        return SourceConnection("json", catalog_url(location))
    if connection.kind not in ("csv", "folder"):
        raise ValueError("Unknown source connection type.")
    path = Path(location).absolute()
    if check_path and (not path.is_file() if connection.kind == "csv" else not path.is_dir()):
        raise ValueError("Select an existing library file or folder.")
    return SourceConnection(connection.kind, str(path.resolve(strict=False)))


def _connection_key(connection):
    location = os.path.normcase(connection.location) if connection.kind in ("csv", "folder") else connection.location
    return connection.kind, location


def _connection_name(connection):
    kind, location = _connection_key(connection)
    if kind == "rest":
        from vibrational_finder.services.rest_library_source import RestConnection

        return RestConnection(url=location, **dict(connection.fields)).source_name
    if kind == "json":
        from vibrational_finder.services.remote_catalog_source import url_library_name

        return url_library_name(location)
    path = Path(connection.location)
    label = path.stem if kind == "csv" else (path.name or str(path))
    prefix = "User" if kind == "csv" else "Folder"
    return f"{prefix}: {label} · {sha256(location.encode('utf-8')).hexdigest()[:12]}"


def _legacy_source_values():
    organization = APP_NAME if os.name == "nt" else "IRRamanPhaseFinder"
    path = app_data_root() / "settings" / "qt" / organization / "Standalone.ini"
    parser = ConfigParser(interpolation=None)
    try:
        parser.read(path, encoding="utf-8-sig")
    except (OSError, UnicodeError, ConfigError):
        return (), ()

    def read_list(key):
        value = parser.get("sources", key, fallback="")
        # QSettings escapes a string again when writing it to an INI file.
        for text in (value, f'"{value}"'):
            try:
                data = json.loads(text)
                if isinstance(data, str):
                    data = json.loads(data)
                if isinstance(data, list):
                    return data
            except (ValueError, RecursionError):
                continue
        return ()

    return read_list("remote_catalogs_v1"), read_list("rest_catalogs_v1")


class SourceSettings:
    def __init__(self, catalog, *, path=None):
        self.catalog = catalog
        self.manager = SpectroscopySourceManager(catalog)
        self.path = Path(path) if path is not None else app_data_root() / "reference-sources.json"
        self.lock_path = self.path.with_suffix(".lock")
        self.connections = {}

    def _read(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("sources"), list):
            raise ValueError("Unsupported source settings file.")
        records = {}
        for row in data["sources"]:
            try:
                config = normalize_connection(SourceConnection(row["kind"], row["location"], tuple(
                    (key, value) for key, value in row.get("fields", {}).items()
                )))
            except (AttributeError, KeyError, OSError, TypeError, ValueError):
                # Invalid entries cannot open adapters or make network requests.
                continue
            records[_connection_key(config)] = config
        return records

    def _write(self, records):
        data = {"version": 1, "sources": [
            {"kind": item.kind, "location": item.location, "fields": dict(item.fields)} for item in records.values()
        ]}
        atomic(self.path, json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"))

    def _apply(self, records):
        current = {_connection_name(config): config for config in records.values()}
        for name in self.connections.keys() - current.keys():
            self.catalog.detach(name)
        for name, item in current.items():
            if name in self.catalog.names() and self.connections.get(name) == item:
                continue
            if item.kind in ("csv", "folder"):
                self.catalog.connect_local(name, Path(item.location), folder=item.kind == "folder")
            elif item.kind == "json":
                self.catalog.add_remote_library(item.location)
            else:
                from vibrational_finder.services.rest_library_source import RestConnection

                self.catalog.add_rest_library(RestConnection(url=item.location, **dict(item.fields)))
        self.connections = current

    def sync(self):
        if not self.path.exists():
            urls, rest = _legacy_source_values()
            if urls or rest:
                self.migrate_legacy(urls, rest)
        self._apply(self._read())

    def migrate_legacy(self, urls, rest):
        with file_lock(self.lock_path):
            if self.path.exists():
                return
            values = [SourceConnection("json", url) for url in urls if isinstance(url, str)]
            for row in rest:
                if isinstance(row, dict) and isinstance(row.get("url"), str):
                    values.append(SourceConnection("rest", row["url"],
                                                   tuple((key, value) for key, value in row.items() if key != "url")))
            records = {}
            for value in values:
                try:
                    config = normalize_connection(value)
                except (OSError, TypeError, ValueError):
                    continue
                records[_connection_key(config)] = config
            self._write(records)
            self._apply(records)

    def connect(self, connection, *, replace_name=None):
        config = normalize_connection(connection, check_path=True)
        key = _connection_key(config)
        with file_lock(self.lock_path):
            records = self._read()
            if replace_name is not None and (key not in records or _connection_name(records[key]) != replace_name):
                raise ValueError("The source changed or the endpoint was modified.")
            updated = {**records, key: config}
            if updated != records:
                self._write(updated)
            self._apply(updated)
        return _connection_name(config)

    def disconnect(self, name):
        with file_lock(self.lock_path):
            records = self._read()
            remaining = {key: value for key, value in records.items() if _connection_name(value) != name}
            if len(records) == len(remaining):
                raise ValueError("Only connected user sources can be disconnected.")
            self._write(remaining)
            self._apply(remaining)

    def name_for(self, identifier):
        name = next((name for name in self.catalog.names() if source_id(name) == identifier), None)
        if name is None:
            raise ValueError("Choose a current spectroscopy source.")
        return name

    def set_enabled(self, name, enabled, *, document=None):
        if type(enabled) is not bool or name not in self.catalog.names():
            raise ValueError("Choose a source and a search setting.")
        before = self.catalog.ui_state.enabled_sources.get(name)
        self.catalog.set_enabled(name, enabled)
        if document is not None and before != enabled:
            document.mark_changed()

    def row(self, status, *, inspect=True):
        name = status.name
        descriptor = self.catalog.descriptor(name)
        category = source_category(descriptor)
        actions = []
        packages = ()
        connection = self.connections.get(name)
        if inspect and name != USER_LIBRARY_NAME:
            try:
                capabilities = self.manager.capabilities(name)
            except (OSError, RuntimeError, ValueError, ImportError):
                capabilities = None
            if capabilities is not None:
                packages = capabilities.packages
                cached = any(p.cached for p in packages)
                if capabilities.can_update:
                    actions.append(SourceOperationView("update", "Update…" if cached else "Download…"))
                if name in ("RRUFF", "OpenSpecy", "Oulu CRD") and packages:
                    from vibrational_finder.interface_model.database_guide import downloads_enabled
                    actions.append(SourceOperationView("browser_zip", "Download in browser", downloads_enabled()))
                if name == "OpenSpecy" and packages:
                    actions.append(SourceOperationView("install_rds", "Install from RDS…"))
                if name in ("RRUFF", "ROD", "WURM", "Oulu CRD") and packages:
                    actions.append(SourceOperationView("install_zip", "Install from ZIP…"))
                if capabilities.can_build_index:
                    installed = all(PathFinder.find_spec(lib) is not None for lib in ("numpy", "scipy", "pybaselines"))
                    actions.append(SourceOperationView("build_index", "Build index",
                                                       installed and (cached if name in ("Oulu CRD", "OpenSpecy") else not descriptor.remote_url or cached)))
                if capabilities.can_clear:
                    actions.append(SourceOperationView("clear", "Clear cache…"))
                if capabilities.can_clear_index:
                    actions.append(SourceOperationView("clear_index", "Clear index…"))
        if descriptor.website:
            actions.append(SourceOperationView("website", "Source page"))
        if connection and connection.kind == "rest":
            actions.append(SourceOperationView("edit", "Edit API…"))
        if connection:
            actions.append(SourceOperationView("disconnect", "Disconnect…"))
        description = descriptor.description or DESCRIPTIONS.get(name) or (
            "Remote spectroscopy library with a local cache." if descriptor.remote_url
            else "Local reference data connected to this Finder."
        )
        return SourceSettingsRow(source_id(name), name, category, status.state, status.enabled,
                                 status.count if inspect and status.state not in {"failed", "not checked"} else None,
                                 status.detail, description, status.website, connection, packages, tuple(actions))

    def rows(self, *, refresh=False, inspect=True):
        if refresh:
            for name in self.catalog.names():
                checkpoint()
                self.catalog.refresh(name)
        return tuple(self.row(status, inspect=inspect) for status in self.catalog.status_rows(inspect=inspect))

    def operate(self, name, operation, package=None):
        checkpoint()
        row = self.row(self.catalog.status_rows((name,))[0])
        if not any(action.id == operation and action.available for action in row.operations):
            if operation == "build_index":
                raise ValueError("Install the scientific libraries and download the source before building its index.")
            raise ValueError("This source does not support the requested operation.")
        result = self.manager.operate(name, operation, package)
        checkpoint()
        self.catalog.refresh(name)
        return result
