"""Local, per-release and per-contribution authorization."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from contextlib import contextmanager
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import RLock
from types import MappingProxyType

from vibrational_finder.plugin_api.project_storage import PROJECT_SCOPES
from vibrational_finder.core.release_identity import ReleaseIdentity as ReleaseIdentity
from vibrational_finder.plugin_api.analysis import DECONVOLUTION_SLOT, GAIN_SLOT, QUANTIFICATION_SLOT
from vibrational_finder.plugin_api.background import BASELINE_SLOT
from vibrational_finder.plugin_api.data_access import DATA_REFERENCE_SET_READ as DATA_REFERENCE_SET_READ
from vibrational_finder.plugin_api.data_access import DATA_SPECTRUM_BLOCK_READ as DATA_SPECTRUM_BLOCK_READ
from vibrational_finder.plugin_api.processing import BAND_DETECTION_SLOT, SMOOTHING_SLOT, TRANSFORM_SLOT
from vibrational_finder.plugin_api.runtime import RUNTIME_INVOKE as RUNTIME_INVOKE


TRUSTED_PYTHON = "runtime.python.trusted"
MATCH_RANK = "search.match.rank"
SCIENCE_BASELINE = "science.baseline"
SCIENCE_TRANSFORM = "science.transform"
SCIENCE_PERMISSIONS = MappingProxyType({
    BASELINE_SLOT: SCIENCE_BASELINE,
    SMOOTHING_SLOT: "science.smoothing",
    BAND_DETECTION_SLOT: "science.band_detection",
})
ANALYSIS_PERMISSIONS = MappingProxyType({
    TRANSFORM_SLOT: SCIENCE_TRANSFORM,
    GAIN_SLOT: "science.gain",
    DECONVOLUTION_SLOT: "science.deconvolution",
    QUANTIFICATION_SLOT: "science.quantification",
})
PLACEMENT_PERMISSIONS = MappingProxyType({
    "toolbar.search": "ui.toolbar.add",
    "menu.plugins": "ui.menu.add",
    "sidebar.processing": "ui.panel.add",
})
_SCOPES = frozenset((TRUSTED_PYTHON, MATCH_RANK))
UI_ACTION_INVOKE = "ui.action.invoke"
UI_PLOT_LAYER_ADD = "ui.plot_layer.add"
UI_WORKSPACE_ADD = "ui.workspace.add"
SELECTED_SPECTRUM_READ = "data.spectrum.selected.read"
PHASE_FIT_READ = "data.phase_fit.selected.read"
SELECTED_BANDS_READ = "data.bands.selected.read"
ARTIFACT_REFERENCES_READ = "data.artifacts.references.read"
ARTIFACT_PAYLOAD_READ_SCOPES = (DATA_SPECTRUM_BLOCK_READ, DATA_REFERENCE_SET_READ)
_CONTRIBUTION_SCOPES = frozenset((
    *SCIENCE_PERMISSIONS.values(), *ANALYSIS_PERMISSIONS.values(), *PLACEMENT_PERMISSIONS.values(), UI_ACTION_INVOKE,
    UI_PLOT_LAYER_ADD, UI_WORKSPACE_ADD, SELECTED_SPECTRUM_READ, SELECTED_BANDS_READ, PHASE_FIT_READ,
    ARTIFACT_REFERENCES_READ, RUNTIME_INVOKE, *ARTIFACT_PAYLOAD_READ_SCOPES, *PROJECT_SCOPES,
))
_CONTRIBUTION_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,119}")
_CONTRIBUTION_LOCK = RLock()
_MAX_POLICY_BYTES = 1024 * 1024


def is_valid_contribution_id(value: object) -> bool:
    return (
        isinstance(value, str) and _CONTRIBUTION_ID.fullmatch(value) is not None
        and not value.startswith("raman.")
    )


def _read_policy(path: Path) -> dict:
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("Plugin permissions cannot be a symbolic link.")
    try:
        with path.open("rb") as handle:
            body = handle.read(_MAX_POLICY_BYTES + 1)
    except FileNotFoundError:
        return {}
    if len(body) > _MAX_POLICY_BYTES:
        raise ValueError("Plugin permissions file is too large.")

    def unique(pairs):
        values = dict(pairs)
        if len(values) != len(pairs):
            raise ValueError("Duplicate plugin permission entry.")
        return values

    state = json.loads(body, object_pairs_hook=unique)
    if not isinstance(state, dict):
        raise ValueError("Invalid plugin permissions file.")
    return state


def _write_policy(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix=".permissions-", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _encode_policy(state: dict[str, list[str]]) -> str:
    return json.dumps(state, sort_keys=True, indent=2) + "\n"


def _valid_scope(scope: object, scopes: frozenset[str]) -> bool:
    return isinstance(scope, str) and scope in scopes


class PermissionStore:
    def __init__(self, root: Path) -> None:
        self.path = Path(root) / "permissions.json"
        self.contribution_path = Path(root) / "contribution-permissions.json"

    def _read(self) -> dict[str, list[str]]:
        state = _read_policy(self.path)
        for key, scopes in state.items():
            values = key.split(":")
            if len(values) != 3:
                raise ValueError("Invalid plugin permission identity.")
            ReleaseIdentity(*values)
            if not isinstance(scopes, list) or not all(_valid_scope(scope, _SCOPES) for scope in scopes):
                raise ValueError("Invalid plugin permissions file.")
        return state

    def _read_contributions(self) -> dict[str, list[str]]:
        state = _read_policy(self.contribution_path)
        for key, scopes in state.items():
            values = key.split(":")
            if len(values) != 4 or not is_valid_contribution_id(values[3]):
                raise ValueError("Invalid plugin contribution permission identity.")
            ReleaseIdentity(*values[:3])
            if (not isinstance(scopes, list)
                    or not all(_valid_scope(scope, _CONTRIBUTION_SCOPES) for scope in scopes)
                    or len(scopes) != len(set(scopes))):
                raise ValueError("Invalid plugin contribution permissions file.")
        return state

    def allowed(self, identity: ReleaseIdentity, scope: str) -> bool:
        if scope not in _SCOPES:
            return False
        try:
            return scope in self._read().get(identity.key, ())
        except (OSError, ValueError, RecursionError):
            return False

    def set_allowed(self, identity: ReleaseIdentity, scope: str, allowed: bool) -> None:
        if scope not in _SCOPES or type(allowed) is not bool:
            raise ValueError("Unknown permission or invalid permission decision.")
        with _CONTRIBUTION_LOCK:
            state = self._read()
            scopes = set(state.get(identity.key, ()))
            if allowed:
                scopes.add(scope)
            else:
                scopes.discard(scope)
            # An empty entry distinguishes an explicit denial from an unreviewed build.
            state[identity.key] = sorted(scopes)
            encoded = _encode_policy(state)
            if len(encoded.encode("utf-8")) > _MAX_POLICY_BYTES:
                raise ValueError("Plugin permissions file is too large.")
            _write_policy(self.path, encoded)

    def decisions(self, identity: ReleaseIdentity) -> frozenset | None:
        """Strict snapshot for updates. Never treat a broken policy as consent."""
        with _CONTRIBUTION_LOCK:
            runtime = self._read().get(identity.key)
            prefix = identity.key + ":"
            grants = {(key[len(prefix):], scope)
                      for key, scopes in self._read_contributions().items() if key.startswith(prefix)
                      for scope in scopes}
            if runtime is None and not grants:
                return None
            return frozenset(grants.union(runtime or ()))

    @contextmanager
    def first_decision(self, identity, scope, grants):
        """Bind a reviewed update to its digest, undoing it if selection fails."""
        with _CONTRIBUTION_LOCK:
            if self.decisions(identity) is not None:
                raise ValueError("Permissions changed. Reopen settings.")
            contributions = {key: True for key in grants if key != scope}
            try:
                self.set_allowed_contributions(identity, contributions)
                self.set_allowed(identity, scope, scope in grants)
                yield
            except BaseException:
                state = self._read()
                if identity.key in state:
                    del state[identity.key]
                    _write_policy(self.path, _encode_policy(state))
                self.set_allowed_contributions(identity, dict.fromkeys(contributions, False))
                raise

    def forget_plugin(self, plugin_id: str) -> None:
        """Discard this profile's grants when a plugin is uninstalled."""
        prefix = plugin_id + ":"
        with _CONTRIBUTION_LOCK:
            for path, state in ((self.path, self._read()), (self.contribution_path, self._read_contributions())):
                remaining = {key: scopes for key, scopes in state.items() if not key.startswith(prefix)}
                if remaining != state:
                    _write_policy(path, _encode_policy(remaining))

    def allowed_contributions(self, identity: ReleaseIdentity) -> frozenset[tuple[str, str]]:
        """Return the grants for exactly this release, without treating trust as a grant."""
        if not isinstance(identity, ReleaseIdentity):
            return frozenset()
        prefix = f"{identity.key}:"
        try:
            return frozenset(
                (key[len(prefix):], scope)
                for key, scopes in self._read_contributions().items() if key.startswith(prefix)
                for scope in scopes
            )
        except (OSError, ValueError, RecursionError):
            return frozenset()

    def allowed_for(self, identity: ReleaseIdentity, contribution_id: str, scope: str) -> bool:
        if not is_valid_contribution_id(contribution_id) or not _valid_scope(scope, _CONTRIBUTION_SCOPES):
            return False
        return (contribution_id, scope) in self.allowed_contributions(identity)

    def set_allowed_for(self, identity: ReleaseIdentity, contribution_id: str, scope: str, allowed: bool) -> None:
        if not is_valid_contribution_id(contribution_id) or not _valid_scope(scope, _CONTRIBUTION_SCOPES):
            raise ValueError("Unknown contribution or permission.")
        self.set_allowed_contributions(identity, {(contribution_id, scope): allowed})

    def set_allowed_contributions(
        self, identity: ReleaseIdentity, decisions: Mapping[tuple[str, str], bool],
    ) -> None:
        """Save all explicit decisions as one atomic update to the contribution policy."""
        if not isinstance(identity, ReleaseIdentity) or not isinstance(decisions, Mapping):
            raise ValueError("Invalid plugin contribution permission decisions.")
        changes = tuple(decisions.items())
        for key, allowed in changes:
            if (not isinstance(key, tuple) or len(key) != 2 or not is_valid_contribution_id(key[0])
                    or not _valid_scope(key[1], _CONTRIBUTION_SCOPES) or type(allowed) is not bool):
                raise ValueError("Unknown contribution, permission, or invalid permission decision.")
        if not changes:
            return
        with _CONTRIBUTION_LOCK:
            state = self._read_contributions()
            for (contribution_id, scope), allowed in changes:
                key = f"{identity.key}:{contribution_id}"
                scopes = set(state.get(key, ()))
                if allowed:
                    scopes.add(scope)
                else:
                    scopes.discard(scope)
                if scopes:
                    state[key] = sorted(scopes)
                else:
                    state.pop(key, None)
            encoded = _encode_policy(state)
            if len(encoded.encode("utf-8")) > _MAX_POLICY_BYTES:
                raise ValueError("Plugin permissions file is too large.")
            _write_policy(self.contribution_path, encoded)
