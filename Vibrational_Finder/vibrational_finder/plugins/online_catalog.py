"""Opt-in, signed catalog for downloading Raman plugin ZIPs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import shutil
import ssl
from tempfile import TemporaryDirectory
from threading import Lock
from urllib.parse import urlsplit
from urllib.request import HTTPSHandler, HTTPRedirectHandler, Request, build_opener

from vibrational_finder.plugins.package_store import inspect_package, stage_verified_stream
from vibrational_finder.plugins.permissions import ReleaseIdentity


_MAX_CATALOG_BYTES = 256 * 1024
_MAX_RELEASES = 256
_MAX_SEQUENCE = (1 << 53) - 1


@dataclass(frozen=True, slots=True)
class OnlineRelease:
    id: str
    name: str
    version: str
    url: str
    sha256: str
    size: int
    source: str = ""


@dataclass(frozen=True, slots=True)
class _Snapshot:
    sequence: int
    digest: str
    expires: datetime
    releases: tuple[OnlineRelease, ...]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _offline() -> bool:
    return os.environ.get("IR_RAMAN_OFFLINE", "").strip().casefold() in {"1", "true", "yes", "on"}


def _require_online() -> None:
    if _offline():
        raise OSError("Plugin catalog is unavailable in offline mode.")


def _https_url(value: object, *, zip_url: bool = False) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 2048 or any(
        ch == "\\" or not 33 <= ord(ch) <= 126 for ch in value
    ):
        raise ValueError("Invalid plugin catalog URL.")
    parts = urlsplit(value)
    if (
        parts.scheme != "https" or not parts.hostname or parts.username is not None
        or parts.password is not None or "#" in value or parts.port == 0
        or (zip_url and not parts.path.lower().endswith(".zip"))
    ):
        raise ValueError("Plugin catalog URLs must use HTTPS without credentials; releases must be ZIPs.")
    return value


class _HTTPSRedirects(HTTPRedirectHandler):
    max_redirections = 4
    max_repeats = 1

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, _https_url(newurl))


def _open_https(url: str):
    import certifi

    request = Request(_https_url(url), headers={"User-Agent": "RamanPhaseFinder/PluginCatalog"})
    context = ssl.create_default_context(cafile=certifi.where())
    opener = build_opener(HTTPSHandler(context=context), _HTTPSRedirects())
    try:
        return opener.open(request, timeout=10)
    except (OSError, HTTPException) as exc:
        raise OSError("Could not retrieve the plugin catalog or ZIP over HTTPS.") from exc


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate key in plugin catalog.")
        result[key] = value
    return result


def _release(row: object) -> OnlineRelease:
    if not isinstance(row, dict) or set(row) != {"id", "name", "version", "url", "sha256", "size"}:
        raise ValueError("Invalid release in plugin catalog.")
    identity = ReleaseIdentity(row["id"], row["version"], row["sha256"])
    name, size = row["name"], row["size"]
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 120 or not name.isprintable():
        raise ValueError("Invalid release name in plugin catalog.")
    if type(size) is not int or size < 1:
        raise ValueError("Invalid ZIP size in plugin catalog.")
    return OnlineRelease(identity.plugin_id, name.strip(), identity.version,
                         _https_url(row["url"], zip_url=True), identity.digest, size)


class OnlineCatalog:
    """Verify a manually trusted feed; checking never fetches a release ZIP."""

    def __init__(self, url: str, key_hex: str) -> None:
        self._url = _https_url(url)
        if not isinstance(key_hex, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", key_hex):
            raise ValueError("Plugin catalog public key must be 32 bytes encoded as hex.")
        try:
            from nacl.signing import VerifyKey
        except ImportError as exc:
            raise ValueError("Online plugin catalogs require PyNaCl.") from exc
        self._key = VerifyKey(bytes.fromhex(key_hex))
        self._snapshot: _Snapshot | None = None
        self._lock = Lock()

    @classmethod
    def from_environment(cls) -> OnlineCatalog | None:
        if _offline():
            return None
        url = os.environ.get("RAMAN_PLUGIN_CATALOG_URL", "").strip()
        key_hex = os.environ.get("RAMAN_PLUGIN_CATALOG_KEY", "").strip()
        if not url and not key_hex:
            from .github_catalog import GitHubCatalog
            return GitHubCatalog()
        if not url or not key_hex:
            raise ValueError("Configure both the plugin catalog URL and its public key.")
        return cls(url, key_hex)

    def _verify(self, data: bytes) -> _Snapshot:
        from nacl.exceptions import BadSignatureError

        if len(data) > _MAX_CATALOG_BYTES:
            raise ValueError("Plugin catalog exceeds the allowed size.")
        try:
            envelope = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_pairs)
            if not isinstance(envelope, dict) or set(envelope) != {"signed", "signature"}:
                raise ValueError("Expected a signed plugin catalog.")
            signed, signature = envelope["signed"], envelope["signature"]
            if not isinstance(signature, str) or not re.fullmatch(r"[0-9a-fA-F]{128}", signature):
                raise ValueError("Invalid plugin catalog signature.")
            canonical = json.dumps(signed, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                                   allow_nan=False).encode("utf-8")
            self._key.verify(canonical, bytes.fromhex(signature))
        except BadSignatureError as exc:
            raise ValueError("Plugin catalog signature does not match the configured public key.") from exc
        except (json.JSONDecodeError, UnicodeError, RecursionError) as exc:
            raise ValueError("Invalid plugin catalog JSON.") from exc

        if (not isinstance(signed, dict) or set(signed) != {"schema", "sequence", "expires", "releases"}
                or type(signed["schema"]) is not int or signed["schema"] != 1):
            raise ValueError("Unsupported plugin catalog schema.")
        sequence, expiry, rows = signed["sequence"], signed["expires"], signed["releases"]
        if type(sequence) is not int or not 0 <= sequence <= _MAX_SEQUENCE:
            raise ValueError("Invalid plugin catalog sequence.")
        if not isinstance(expiry, str) or not re.fullmatch(r"[0-9]{4}(?:-[0-9]{2}){2}T[0-9]{2}(?::[0-9]{2}){2}Z", expiry):
            raise ValueError("Plugin catalog expiry must use UTC, YYYY-MM-DDTHH:MM:SSZ.")
        expires = datetime.fromisoformat(expiry)
        if expires <= _utc_now():
            raise ValueError("Plugin catalog has expired.")
        if not isinstance(rows, list) or len(rows) > _MAX_RELEASES:
            raise ValueError("Invalid release list in plugin catalog.")
        releases = tuple(_release(row) for row in rows)
        if len({(release.id, release.version) for release in releases}) != len(releases):
            raise ValueError("Duplicate release in plugin catalog.")
        return _Snapshot(sequence, sha256(canonical).hexdigest(), expires, releases)

    def check(self) -> tuple[OnlineRelease, ...]:
        _require_online()
        with _open_https(self._url) as response:
            snapshot = self._verify(response.read(_MAX_CATALOG_BYTES + 1))
        with self._lock:
            prior = self._snapshot
            if prior is not None and (snapshot.sequence < prior.sequence or (
                snapshot.sequence == prior.sequence and snapshot.digest != prior.digest
            )):
                raise ValueError("Plugin catalog sequence moved backwards or was reused.")
            self._snapshot = snapshot
        return snapshot.releases

    def _require_release(self, release: OnlineRelease) -> None:
        _require_online()
        snapshot = self._snapshot
        if snapshot is None or release not in snapshot.releases:
            raise ValueError("The ZIP is not listed in the latest verified plugin catalog.")
        if snapshot.expires <= _utc_now():
            raise ValueError("Plugin catalog has expired. Check for plugins again.")

    def download(self, release: OnlineRelease, path: Path) -> Path:
        """Save a selected ZIP only after checking its exact signed release metadata."""
        self._require_release(release)
        target = Path(path)
        with TemporaryDirectory(dir=target.parent, prefix=".catalog-") as temporary:
            staging = Path(temporary) / "release.zip"
            if release.size > shutil.disk_usage(temporary).free:
                raise OSError("Not enough disk space to download this plugin.")
            with _open_https(release.url) as response:
                try:
                    stage_verified_stream(response, staging, size=release.size, digest=release.sha256)
                except ValueError as exc:
                    raise ValueError("Downloaded ZIP does not match the catalog size or checksum.") from exc
            manifest = inspect_package(staging).manifest
            if (manifest.id, manifest.version) != (release.id, release.version):
                raise ValueError("Downloaded ZIP does not match the catalog plugin ID and version.")
            with self._lock:
                self._require_release(release)
                staging.replace(target)
        return target
