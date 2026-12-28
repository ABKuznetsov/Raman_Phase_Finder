"""Install local Raman packages without executing their contents."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from contextlib import contextmanager, ExitStack, nullcontext
from hashlib import file_digest, sha256
import json
import keyword
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import RLock
from typing import TypeVar
from zipfile import BadZipFile, ZipFile
from vibrational_finder.core.app_paths import system_path
from vibrational_finder.plugin_api.project_storage import PROJECT_SCOPES
from vibrational_finder.core.app_paths import app_data_root, host_root, shared_plugins_root

from vibrational_finder.cancellation import JobCancelled
from vibrational_finder.plugin_api.analysis import MATCH_SLOT
from vibrational_finder.plugin_api.background import BASELINE_SLOT, ParameterSpec
from vibrational_finder.plugin_api.custom_analysis import (
    CUSTOM_KINDS, CUSTOM_SLOT, MAX_CUSTOM_INPUTS, MAX_CUSTOM_OUTPUTS, CustomInputPort, CustomOutputPort,
)
from vibrational_finder.plugin_api.match_recipe import MatchRecipe, parse_match_recipe
from vibrational_finder.plugin_api.processing import BAND_DETECTION_SLOT, SMOOTHING_SLOT
from vibrational_finder.plugin_api.ui import UI_ACTION_SLOT, UI_MENU_SLOT, UI_PANEL_SLOT, UI_PLOT_LAYER_SLOT, UI_WORKSPACE_SLOT
from vibrational_finder.plugin_api.workflow import PIPELINE_SLOT
from vibrational_finder.plugins import API_VERSION, PEAK_SHAPE, REFERENCE_CODEC_SLOT, SOURCE
from vibrational_finder.plugins.local_match_model import MODEL_PATH, parse_model
from vibrational_finder.plugins.permissions import (
    ANALYSIS_PERMISSIONS, ARTIFACT_PAYLOAD_READ_SCOPES, ARTIFACT_REFERENCES_READ, MATCH_RANK, PLACEMENT_PERMISSIONS,
    RUNTIME_INVOKE, SCIENCE_PERMISSIONS,
    PHASE_FIT_READ, SELECTED_BANDS_READ, SELECTED_SPECTRUM_READ, TRUSTED_PYTHON, UI_ACTION_INVOKE,
    UI_PLOT_LAYER_ADD, UI_WORKSPACE_ADD,
    PermissionStore, ReleaseIdentity, is_valid_contribution_id,
)


_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
_VERSION = re.compile(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}(?:-[a-zA-Z0-9-]{1,30})?")
_MEMBER = re.compile(r"payload/(?:[A-Za-z_][A-Za-z_0-9]*/)*[A-Za-z_][A-Za-z_0-9]*\.py")
_HASH = re.compile(r"[0-9a-f]{64}")
_NUMERICAL_ENTRYPOINT = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
_PARAMETER_ID = re.compile(r"[a-zA-Z_][a-zA-Z_0-9-]{0,63}")
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(10)), *(f"lpt{i}" for i in range(10))}
_STATE_LOCK = RLock()
# The reviewed manifest pins the requested scopes and every executable file.
# The Windows installer and the per-user defaults must agree on this exact build.
PUBLICATION_RELEASE = ReleaseIdentity(
    "raman-publication", "0.1.4", "14fad936dcbed0d3b1af68ee6446edb51c7e962dbcd36ce943fbe21b6b974b00",
)
PUBLICATION_PREVIOUS = ReleaseIdentity(
    "raman-publication", "0.1.3", "64aff99bdb98e30bc7fc3ad2d930ce0ea8b7c0bed5131f84acfce40258b087a0",
)
PUBLICATION_ORIGINAL = ReleaseIdentity(
    "raman-publication", "0.1.2", "94da539069891068382f17935a1716babf2accf95629b5f3b17dc0e90499b880",
)
# The first two DFT releases declared only the Open command and its menu item.
# Their Windows installer may have removed the ZIP while keeping the user's grants.
PUBLICATION_LEGACY = (
    ReleaseIdentity("raman-publication", "0.1.1", "c4a0ecd7be9b13cbe53f6f7c8af87081c97e0479f72e8ed11659fa0e4f070320"),
    ReleaseIdentity("raman-publication", "0.1.0", "a3e54f64466ed837f2073eb96568fd39d67520e647ecdf3576f196a0616c1626"),
)
_AMCR_RUNTIME_DIR = re.compile(r"(?:\.retired-)?([0-9]+\.[0-9]+\.[0-9]+)")
PYTHON_RUNTIME = "trusted_python"
LINEAR_MATCH_RUNTIME = "linear_match_v1"
BACKGROUND_WORKER_RUNTIME = "background_worker_v1"
PROCESSING_WORKER_RUNTIME = "processing_worker_v1"
NUMERICAL_BUNDLE_RUNTIME = "processing_bundle_v1"
MATCH_WORKER_RUNTIME = "match_worker_v1"
CUSTOM_WORKER_RUNTIME = "custom_worker_v1"
CUSTOM_NAMED_WORKER_RUNTIME = "custom_worker_v2"
CUSTOM_MULTI_WORKER_RUNTIME = "custom_worker_v3"
NUMERICAL_WORKER_RUNTIMES = (
    BACKGROUND_WORKER_RUNTIME, PROCESSING_WORKER_RUNTIME, NUMERICAL_BUNDLE_RUNTIME, MATCH_WORKER_RUNTIME,
    CUSTOM_WORKER_RUNTIME, CUSTOM_NAMED_WORKER_RUNTIME, CUSTOM_MULTI_WORKER_RUNTIME,
)
BACKGROUND_ENTRYPOINT = "payload/__init__.py"
_MAX_NUMERICAL_BUNDLE_METHODS = 16
_MAX_PRESENTATION_CONTRIBUTIONS = 64
_MAX_ANALYSIS_CONTRIBUTIONS = 64
RESTART_ACTIVATION = "restart"
REFRESH_PEAK_SHAPES = "refresh_peak_shapes"
REFRESH_REFERENCE_SOURCES = "refresh_reference_sources"
REFRESH_REFERENCE_CODECS = "refresh_reference_codecs"
REFRESH_PRESENTATION = "refresh_presentation"
REFRESH_ANALYSIS_METHODS = "refresh_analysis_methods"
REFRESH_MATCH_RANKERS = "refresh_match_rankers"
REFRESH_BACKGROUND_METHODS = "refresh_background_methods"
REFRESH_PROCESSING_METHODS = "refresh_processing_methods"
REFRESH_MATCH_METHODS = "refresh_match_methods"
REFRESH_CUSTOM_METHODS = "refresh_custom_methods"
_WORKER_ACTIVATIONS = {
    BACKGROUND_WORKER_RUNTIME: REFRESH_BACKGROUND_METHODS,
    PROCESSING_WORKER_RUNTIME: REFRESH_PROCESSING_METHODS,
    NUMERICAL_BUNDLE_RUNTIME: REFRESH_PROCESSING_METHODS,
    MATCH_WORKER_RUNTIME: REFRESH_MATCH_METHODS,
    CUSTOM_WORKER_RUNTIME: REFRESH_CUSTOM_METHODS,
    CUSTOM_NAMED_WORKER_RUNTIME: REFRESH_CUSTOM_METHODS,
    CUSTOM_MULTI_WORKER_RUNTIME: REFRESH_CUSTOM_METHODS,
}
_WORKER_SLOTS = {
    BACKGROUND_WORKER_RUNTIME: (BASELINE_SLOT,),
    PROCESSING_WORKER_RUNTIME: (SMOOTHING_SLOT, BAND_DETECTION_SLOT),
    NUMERICAL_BUNDLE_RUNTIME: (BASELINE_SLOT, SMOOTHING_SLOT, BAND_DETECTION_SLOT),
    MATCH_WORKER_RUNTIME: (MATCH_SLOT,),
    CUSTOM_WORKER_RUNTIME: (CUSTOM_SLOT,),
    CUSTOM_NAMED_WORKER_RUNTIME: (CUSTOM_SLOT,),
    CUSTOM_MULTI_WORKER_RUNTIME: (CUSTOM_SLOT,),
}
_SINGLE_SLOT_ACTIVATIONS = {
    REFRESH_PEAK_SHAPES: PEAK_SHAPE,
    REFRESH_REFERENCE_SOURCES: SOURCE,
    REFRESH_REFERENCE_CODECS: REFERENCE_CODEC_SLOT,
}
LIVE_PYTHON_ACTIVATIONS = frozenset((*_SINGLE_SLOT_ACTIVATIONS, REFRESH_PRESENTATION, REFRESH_ANALYSIS_METHODS))
_PRESENTATION_SCOPES = {
    UI_ACTION_SLOT: frozenset((
        UI_ACTION_INVOKE, SELECTED_SPECTRUM_READ, SELECTED_BANDS_READ, PHASE_FIT_READ, ARTIFACT_REFERENCES_READ, RUNTIME_INVOKE,
        *ARTIFACT_PAYLOAD_READ_SCOPES, *PROJECT_SCOPES,
    )),
    UI_MENU_SLOT: frozenset((PLACEMENT_PERMISSIONS["menu.plugins"], PLACEMENT_PERMISSIONS["toolbar.search"])),
    UI_PANEL_SLOT: frozenset((PLACEMENT_PERMISSIONS["sidebar.processing"],)),
    UI_PLOT_LAYER_SLOT: frozenset((UI_PLOT_LAYER_ADD,)),
    UI_WORKSPACE_SLOT: frozenset((UI_WORKSPACE_ADD,)),
}
PRESENTATION_LIVE_SLOTS = frozenset((*_PRESENTATION_SCOPES, PIPELINE_SLOT))
ANALYSIS_LIVE_SLOTS = frozenset(ANALYSIS_PERMISSIONS)


@dataclass(frozen=True, slots=True)
class NumericalMethodDeclaration:
    slot: str
    id: str
    label: str
    parameters: tuple[ParameterSpec, ...]
    entrypoint: str | None = None
    recipe: MatchRecipe | None = None
    input_kind: str | None = None
    output_kind: str | None = None
    input_ports: tuple[CustomInputPort, ...] = ()
    output_ports: tuple[CustomOutputPort, ...] = ()
    placements: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class PresentationContributionDeclaration:
    slot: str
    id: str
    label: str
    access: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AnalysisContributionDeclaration:
    slot: str
    id: str
    label: str
    access: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PackageManifest:
    id: str
    version: str
    api_version: int
    author: str
    name: str
    contributions: tuple[tuple[str, str], ...]
    files: tuple[tuple[str, str], ...]
    identity: ReleaseIdentity
    runtime: str
    permissions: tuple[str, ...]
    activation: str
    sdk_version: int | None = None
    background_label: str | None = None
    background_parameters: tuple[ParameterSpec, ...] = ()
    numerical_methods: tuple[NumericalMethodDeclaration, ...] = ()
    presentation_contributions: tuple[PresentationContributionDeclaration, ...] = ()
    analysis_contributions: tuple[AnalysisContributionDeclaration, ...] = ()
    source_bytes: bytes = field(default=b"", repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class PackagePreview:
    manifest: PackageManifest
    sha256: str


@dataclass(frozen=True, slots=True)
class InstalledPlugin:
    id: str
    version: str
    enabled: bool
    previous: str | None
    path: Path
    last_active: str | None = None
    history: tuple[str, ...] = ()
    last_active_digest: str | None = None


def _plugin_id(value: object) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value) or value in _RESERVED or value == "raman-gaussian":
        raise ValueError("Invalid plugin ID.")
    return value


def _version(value: object) -> str:
    if not isinstance(value, str) or not _VERSION.fullmatch(value):
        raise ValueError("Invalid plugin version.")
    return value


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate manifest or state key: {key}")
        result[key] = value
    return result


def _background_parameters(raw: object) -> tuple[ParameterSpec, ...]:
    if not isinstance(raw, list) or len(raw) > 32:
        raise ValueError("Background parameters must be a list of at most 32 declarations.")
    required = {"id", "label", "kind", "default", "minimum", "maximum", "step"}
    seen = set()
    parameters = []
    for row in raw:
        if not isinstance(row, dict) or not required <= row.keys() or row.keys() - (required | {"odd_only"}):
            raise ValueError("Invalid background parameter declaration.")
        ident, label = row["id"], row["label"]
        if (not isinstance(ident, str) or not _PARAMETER_ID.fullmatch(ident) or ident in seen
                or not isinstance(label, str) or not 0 < len(label.strip()) <= 120
                or not isinstance(row["kind"], str)
                or type(row.get("odd_only", False)) is not bool):
            raise ValueError("Background parameters require unique IDs, labels and valid options.")
        seen.add(ident)
        parameters.append(ParameterSpec(**{**row, "label": label.strip()}))
    return tuple(parameters)


_CustomPort = TypeVar("_CustomPort", CustomInputPort, CustomOutputPort)


def _custom_ports(
    raw: object, port_type: type[_CustomPort], *, maximum: int, direction: str,
) -> tuple[_CustomPort, ...]:
    if not isinstance(raw, list) or not 1 <= len(raw) <= maximum:
        raise ValueError(f"Named custom analysis requires 1–{maximum} {direction}s.")
    ports = []
    seen = set()
    for item in raw:
        if not isinstance(item, dict) or set(item) != {"name", "label", "kind"}:
            raise ValueError(f"Custom {direction} declarations must contain exactly a name, label and kind.")
        port = port_type(**item)
        if port.name in seen:
            raise ValueError(f"Custom {direction} names must be unique.")
        seen.add(port.name)
        ports.append(port)
    return tuple(ports)


def _numerical_methods(
    runtime: str, declared: list[dict], contributions: list[tuple[str, str]],
) -> tuple[NumericalMethodDeclaration, ...]:
    is_bundle = runtime == NUMERICAL_BUNDLE_RUNTIME
    is_match = runtime == MATCH_WORKER_RUNTIME
    is_multi_custom = runtime == CUSTOM_MULTI_WORKER_RUNTIME
    is_named_custom = runtime == CUSTOM_NAMED_WORKER_RUNTIME or is_multi_custom
    is_custom = runtime == CUSTOM_WORKER_RUNTIME or is_named_custom
    named_entrypoint = is_bundle or is_match or is_custom
    maximum = _MAX_NUMERICAL_BUNDLE_METHODS if is_bundle else 1
    if not 1 <= len(contributions) <= maximum:
        raise ValueError(f"A {runtime} package requires between one and {maximum} numerical methods.")
    keys = {"slot", "id", "label", "parameters"}
    if named_entrypoint:
        keys.add("entrypoint")
    if is_match:
        keys.add("recipe")
    if is_custom:
        keys.update(("inputs" if is_named_custom else "input_kind", "outputs" if is_multi_custom else "output_kind"))
    methods = []
    method_ids: set[str] = set()
    entrypoints: set[str] = set()
    for (slot, method_id), item in zip(contributions, declared, strict=True):
        label = item.get("label")
        if (item.keys() - {"placements"} != keys or slot not in _WORKER_SLOTS[runtime]
                or not is_valid_contribution_id(method_id) or method_id in method_ids or not isinstance(label, str)
                or not 0 < len(label.strip()) <= 120):
            raise ValueError("Numerical methods require unique IDs, a supported slot, labels and parameter declarations.")
        method_ids.add(method_id)
        placements = None
        if "placements" in item:
            declared_placements = item["placements"]
            if slot not in SCIENCE_PERMISSIONS:
                raise ValueError("This numerical method slot does not support placements.")
            if (
                not isinstance(declared_placements, list) or len(declared_placements) > len(PLACEMENT_PERMISSIONS)
                or not all(isinstance(value, str) and value in PLACEMENT_PERMISSIONS for value in declared_placements)
                or len(set(declared_placements)) != len(declared_placements)
            ):
                raise ValueError("Method placements must be a list of unique supported placement IDs.")
            placements = tuple(declared_placements)
        entrypoint = None
        if named_entrypoint:
            entrypoint = item["entrypoint"]
            if (not isinstance(entrypoint, str) or not _NUMERICAL_ENTRYPOINT.fullmatch(entrypoint)
                    or keyword.iskeyword(entrypoint) or entrypoint in entrypoints):
                raise ValueError("Named numerical methods require unique public Python entrypoint names.")
            entrypoints.add(entrypoint)
        input_kind = output_kind = None
        input_ports: tuple[CustomInputPort, ...] = ()
        output_ports: tuple[CustomOutputPort, ...] = ()
        if is_custom:
            if is_multi_custom:
                output_ports = _custom_ports(
                    item["outputs"], CustomOutputPort, maximum=MAX_CUSTOM_OUTPUTS, direction="output",
                )
            else:
                output_kind = item["output_kind"]
                if not isinstance(output_kind, str) or output_kind not in CUSTOM_KINDS:
                    raise ValueError("Custom analysis requires one supported output kind.")
            if is_named_custom:
                input_ports = _custom_ports(
                    item["inputs"], CustomInputPort, maximum=MAX_CUSTOM_INPUTS, direction="input",
                )
            else:
                input_kind = item["input_kind"]
                if not isinstance(input_kind, str) or input_kind not in CUSTOM_KINDS:
                    raise ValueError("Custom analysis requires one supported input kind.")
        methods.append(NumericalMethodDeclaration(slot, method_id, label.strip(),
                                                  _background_parameters(item["parameters"]), entrypoint=entrypoint,
                                                  recipe=parse_match_recipe(item["recipe"]) if is_match else None,
                                                  input_kind=input_kind, output_kind=output_kind, input_ports=input_ports,
                                                  output_ports=output_ports, placements=placements))
    return tuple(methods)


def _presentation_contributions(
    plugin_id: str, declared: list[dict],
) -> tuple[PresentationContributionDeclaration, ...]:
    declarations = []
    seen: set[str] = set()
    prefix = f"{plugin_id}."
    required = {"slot", "id", "access"}
    for item in declared:
        slot = item["slot"]
        if slot not in _PRESENTATION_SCOPES:
            continue
        if len(declarations) >= _MAX_PRESENTATION_CONTRIBUTIONS:
            raise ValueError(f"A plugin may declare at most {_MAX_PRESENTATION_CONTRIBUTIONS} UI contributions.")
        ident = item["id"]
        label = item.get("label", ident)
        if (not required <= item.keys() or item.keys() - (required | {"label"})
                or not is_valid_contribution_id(ident) or not ident.startswith(prefix)
                or len(ident) <= len(prefix) or ident in seen):
            raise ValueError("UI contributions require unique plugin-qualified IDs and explicit access scopes.")
        if not isinstance(label, str) or not 0 < len(label.strip()) <= 120 or not label.isprintable():
            raise ValueError("UI contribution labels must be printable text of at most 120 characters.")
        access = item["access"]
        allowed = _PRESENTATION_SCOPES[slot]
        if (not isinstance(access, list) or not 1 <= len(access) <= len(allowed)
                or not all(isinstance(scope, str) and scope in allowed for scope in access)
                or len(access) != len(set(access))
                or (slot == UI_ACTION_SLOT and UI_ACTION_INVOKE not in access)
                or (slot == UI_MENU_SLOT and len(access) != 1)):
            raise ValueError(f"Invalid access scopes for UI contribution {ident!r} ({slot}).")
        for action_scope in (RUNTIME_INVOKE, *ARTIFACT_PAYLOAD_READ_SCOPES):
            if action_scope in access and ARTIFACT_REFERENCES_READ not in access:
                raise ValueError(
                    f"UI action {ident!r} must declare {ARTIFACT_REFERENCES_READ!r} to use {action_scope!r}."
                )
        declarations.append(PresentationContributionDeclaration(slot, ident, label.strip(), tuple(access)))
        seen.add(ident)
    return tuple(declarations)


def _analysis_contributions(
    plugin_id: str, declared: list[dict],
) -> tuple[AnalysisContributionDeclaration, ...]:
    declarations = []
    seen: set[str] = set()
    prefix = f"{plugin_id}."
    for item in declared:
        scope = ANALYSIS_PERMISSIONS.get(item["slot"])
        if scope is None or "access" not in item:
            continue  # Older trusted analysis providers remain headless.
        if len(declarations) >= _MAX_ANALYSIS_CONTRIBUTIONS:
            raise ValueError(f"A plugin may expose at most {_MAX_ANALYSIS_CONTRIBUTIONS} analysis providers.")
        ident = item["id"]
        if (item.keys() - {"slot", "id", "access", "label"}
                or not is_valid_contribution_id(ident) or not ident.startswith(prefix)
                or len(ident) <= len(prefix) or ident in seen):
            raise ValueError("Desktop analysis providers require unique plugin-qualified IDs.")
        label = item.get("label", ident)
        if not isinstance(label, str) or not label.strip() or len(label) > 120 or not label.isprintable():
            raise ValueError("Analysis provider labels must be printable text of at most 120 characters.")
        if item["access"] != [scope]:
            raise ValueError(f"Analysis provider {ident!r} must declare exactly {scope!r} for desktop access.")
        declarations.append(AnalysisContributionDeclaration(item["slot"], ident, label.strip(), (scope,)))
        seen.add(ident)
    return tuple(declarations)


def _manifest(contents: bytes) -> PackageManifest:
    try:
        raw = json.loads(contents, object_pairs_hook=_unique_pairs)
    except RecursionError as exc:
        raise ValueError("Plugin manifest is too deeply nested.") from exc
    if not isinstance(raw, dict):
        raise ValueError("Plugin manifest must be an object.")
    ident = _plugin_id(raw.get("id"))
    version = _version(raw.get("version"))
    api = raw.get("api_version")
    if type(api) is not int or api != API_VERSION:
        raise ValueError(f"Unsupported plugin API {api!r}; this Raman build supports API {API_VERSION}.")
    author, name = raw.get("author"), raw.get("name", ident)
    if not all(isinstance(item, str) and 0 < len(item.strip()) <= 120 for item in (author, name)):
        raise ValueError("Plugin name and author are required.")
    declared = raw.get("contributions")
    if not isinstance(declared, list):
        raise ValueError("Plugin contributions must be a list.")
    contributions: list[tuple[str, str]] = []
    for item in declared:
        if not isinstance(item, dict):
            raise ValueError("Invalid plugin contribution.")
        slot, item_id = item.get("slot"), item.get("id")
        if not all(isinstance(value, str) and 0 < len(value) <= 120 for value in (slot, item_id)):
            raise ValueError("Plugin contribution requires a slot and an ID.")
        access = item.get("access")
        if slot != UI_ACTION_SLOT and isinstance(access, list):
            for action_scope in (RUNTIME_INVOKE, *ARTIFACT_PAYLOAD_READ_SCOPES, *PROJECT_SCOPES):
                if action_scope in access:
                    raise ValueError(f"Only UI actions can declare {action_scope!r} access.")
        key = (slot, item_id)
        if key in contributions:
            raise ValueError("Plugin contributions must be unique.")
        contributions.append(key)
    runtime = raw.get("runtime", PYTHON_RUNTIME)
    if (runtime == PYTHON_RUNTIME or runtime in NUMERICAL_WORKER_RUNTIMES) and "runtime_requires" in raw:
        from vibrational_finder.runtime_compat import plugin_constraints
        plugin_constraints(raw)
    if not isinstance(runtime, str):
        raise ValueError(f"Unknown plugin runtime: {runtime!r}")
    files = raw.get("files")
    if not isinstance(files, dict):
        raise ValueError("Invalid file list in plugin manifest.")
    sdk_version = None
    background_label = None
    background_parameters = ()
    numerical_methods = ()
    presentation_contributions = ()
    analysis_contributions = ()
    if runtime == PYTHON_RUNTIME:
        if BACKGROUND_ENTRYPOINT not in files or raw.get("permissions", [TRUSTED_PYTHON]) != [TRUSTED_PYTHON]:
            raise ValueError("A Python plugin requires an entry point and the trusted Python permission.")
        if any(slot in (BASELINE_SLOT, SMOOTHING_SLOT, BAND_DETECTION_SLOT, CUSTOM_SLOT) for slot, _ in contributions):
            raise ValueError("Numerical method contributions require a separate worker runtime.")
        presentation_contributions = _presentation_contributions(ident, declared)
        analysis_contributions = _analysis_contributions(ident, declared)
        permissions = (TRUSTED_PYTHON,)
    elif runtime == LINEAR_MATCH_RUNTIME:
        keys = {"id", "version", "api_version", "author", "name", "runtime", "permissions", "contributions",
                "files", "activation"}
        if (
            set(raw) - keys or set(files) != {MODEL_PATH} or raw.get("permissions") != [MATCH_RANK]
            or len(contributions) != 1 or contributions[0][0] != "match_ranker"
        ):
            raise ValueError("A data-only Match package may contain only one model and request only Match permission.")
        permissions = (MATCH_RANK,)
    elif runtime in NUMERICAL_WORKER_RUNTIMES:
        keys = {"id", "version", "api_version", "sdk_version", "author", "name", "runtime", "permissions", "runtime_requires",
                "activation", "contributions", "files"}
        sdk_version = raw.get("sdk_version")
        if (
            set(raw) - keys or type(sdk_version) is not int or sdk_version != 1 or ident == "raman"
            or set(files) != {BACKGROUND_ENTRYPOINT} or raw.get("permissions") != [TRUSTED_PYTHON]
        ):
            raise ValueError("A numerical worker requires SDK 1 and one trusted Python source file.")
        numerical_methods = _numerical_methods(runtime, declared, contributions)
        background_label = numerical_methods[0].label
        background_parameters = numerical_methods[0].parameters
        permissions = (TRUSTED_PYTHON,)
    else:
        raise ValueError(f"Unknown plugin runtime: {runtime!r}")
    activation = raw.get("activation", RESTART_ACTIVATION)
    if not isinstance(activation, str) or activation not in (
        RESTART_ACTIVATION, REFRESH_MATCH_RANKERS, *_WORKER_ACTIVATIONS.values(), *LIVE_PYTHON_ACTIVATIONS,
    ):
        raise ValueError("Unknown plugin activation action.")
    if activation == REFRESH_PRESENTATION and (
        runtime != PYTHON_RUNTIME or raw.get("permissions") != [TRUSTED_PYTHON]
        or not presentation_contributions or any(slot not in PRESENTATION_LIVE_SLOTS for slot, _ in contributions)
    ):
        raise ValueError(
            "Immediate presentation activation requires UI contributions, optionally declarative workflows, "
            "and explicit trusted Python permission."
        )
    if activation == REFRESH_ANALYSIS_METHODS and (
        runtime != PYTHON_RUNTIME or raw.get("permissions") != [TRUSTED_PYTHON]
        or not analysis_contributions or len(analysis_contributions) != len(contributions)
    ):
        raise ValueError(
            "Immediate analysis activation requires only explicitly scoped Transform, Gain, Deconvolution "
            "or Quantification providers and explicit trusted Python permission."
        )
    if activation in _SINGLE_SLOT_ACTIVATIONS and (
        runtime != PYTHON_RUNTIME or raw.get("permissions") != [TRUSTED_PYTHON]
        or not contributions or any(slot != _SINGLE_SLOT_ACTIVATIONS[activation] for slot, _ in contributions)
    ):
        slot = _SINGLE_SLOT_ACTIVATIONS[activation].replace("_", " ")
        raise ValueError(f"Immediate activation requires only {slot} contributions and explicit trusted Python permission.")
    if activation == REFRESH_MATCH_RANKERS and runtime != LINEAR_MATCH_RUNTIME:
        raise ValueError("Immediate Match refresh requires a data-only Match package.")
    if ((runtime in NUMERICAL_WORKER_RUNTIMES or activation in _WORKER_ACTIVATIONS.values())
            and activation != _WORKER_ACTIVATIONS.get(runtime)):
        raise ValueError("Numerical worker activation must match the declared runtime.")
    seen: set[str] = set()
    for path, digest in files.items():
        if (
            not (path == MODEL_PATH if runtime == LINEAR_MATCH_RUNTIME else _MEMBER.fullmatch(path))
            or any(part.split(".")[0].casefold() in _RESERVED for part in path.split("/"))
            or path.casefold() in seen
            or not isinstance(digest, str)
            or not _HASH.fullmatch(digest)
        ):
            raise ValueError(f"Invalid plugin member: {path!r}")
        seen.add(path.casefold())
    return PackageManifest(
        ident, version, api, author.strip(), name.strip(), tuple(contributions), tuple(files.items()),
        ReleaseIdentity(ident, version, sha256(contents).hexdigest()), runtime, permissions, activation,
        sdk_version, background_label, background_parameters, numerical_methods,
        presentation_contributions=presentation_contributions,
        analysis_contributions=analysis_contributions,
        source_bytes=contents,
    )


def stage_verified_stream(source, target: Path, *, size: int, digest: str) -> None:
    """Stream into a private staging tree. Core verifies the exact bytes before publication."""
    from vibrational_finder.core.scientific_core_runtime import require_scientific_core

    require_scientific_core()
    from scientific_core import ContentFingerprint
    from scientific_core.transport import DataRef, FileResolver

    expected = DataRef(ContentFingerprint("raw-bytes-v1", digest), size)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Use a private, disposable resolver per transfer. Move the verified blob
    # on the same filesystem instead of reading it back into a bytes object.
    with TemporaryDirectory(dir=target.parent, prefix=".transfer-") as directory:
        resolver = FileResolver(directory)
        ref = resolver.put(source, expected)
        (resolver.directory / ref.fingerprint.sha256).replace(target)


def _check_archive_files(archive: ZipFile, manifest: PackageManifest, staging: Path | None,
                         assets: dict[str, bytes] | None = None) -> None:
    for name, expected in manifest.files:
        with archive.open(name) as source:
            if name == MODEL_PATH or assets is not None:
                data = source.read()
                if sha256(data).hexdigest() != expected:
                    raise ValueError(f"Plugin checksum failed: {name}")
                if name == MODEL_PATH:
                    parse_model(data)
                if assets is not None:
                    assets[name] = data
                if staging is not None:
                    target = staging / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
            elif staging is None:
                # A preview never writes the payload or executes plugin code.
                if file_digest(source, "sha256").hexdigest() != expected:
                    raise ValueError(f"Plugin checksum failed: {name}")
            else:
                try:
                    stage_verified_stream(source, staging / name, size=archive.getinfo(name).file_size,
                                          digest=expected)
                except ValueError as exc:
                    raise ValueError(f"Plugin checksum failed: {name}: {exc}") from exc


@contextmanager
def _read_archive(path: Path, expected_sha256: str | None = None, *, store: PluginStore | None = None,
                  assets: dict[str, bytes] | None = None):
    with ExitStack() as cleanup:
        staging = None
        with path.open("rb") as handle:
            before = os.fstat(handle.fileno())
            digest = file_digest(handle, "sha256").hexdigest()
            if expected_sha256 is not None and digest != expected_sha256:
                raise ValueError("The plugin file changed after it was reviewed.")
            handle.seek(0)
            try:
                with ZipFile(handle) as archive:
                    infos = archive.infolist()
                    names = [entry.filename for entry in infos]
                    if (
                        len({name.casefold() for name in names}) != len(names)
                        or "plugin.json" not in names
                        or any(entry.orig_filename != entry.filename or entry.flag_bits & 1
                               or stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG) for entry in infos)
                    ):
                        raise ValueError("Invalid plugin archive members.")
                    manifest_bytes = archive.read("plugin.json")
                    manifest = _manifest(manifest_bytes)
                    if set(names) != {"plugin.json", *(name for name, _ in manifest.files)}:
                        raise ValueError("Plugin archive does not match its manifest.")
                    if store is not None:
                        store._require_runtime(manifest)
                        install_root = store.root
                        if install_root.is_symlink():
                            raise ValueError("Plugin storage cannot be a symbolic link.")
                        install_root.mkdir(parents=True, exist_ok=True)
                        if sum(info.file_size for info in infos) > shutil.disk_usage(install_root).free:
                            raise OSError("Not enough disk space to install this plugin.")
                        directory = cleanup.enter_context(TemporaryDirectory(dir=install_root, prefix=".staging-"))
                        staging = Path(directory) / "content"
                        staging.mkdir()
                        (staging / "plugin.json").write_bytes(manifest_bytes)
                    _check_archive_files(archive, manifest, staging, assets)
            except (BadZipFile, NotImplementedError, RuntimeError) as exc:
                raise ValueError("Could not read the Raman plugin archive.") from exc
            after = os.fstat(handle.fileno())
            if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                    after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                raise ValueError("The plugin file changed during verification.")
        yield PackagePreview(manifest, digest), staging


def inspect_package(path: Path) -> PackagePreview:
    with _read_archive(path) as (preview, _):
        return preview


def rollback_digest(folder: Path) -> str | None:
    """Only offer to discard a release we can identify for later recovery."""
    package = folder / "package.zip"
    marker = folder / ".archive-sha256"
    if package.is_symlink() or marker.is_symlink():
        raise ValueError("Plugin rollback files cannot be symbolic links.")
    if package.is_file():
        return inspect_package(package).sha256
    try:
        digest = marker.read_text(encoding="ascii")
    except FileNotFoundError:
        return None
    if not _HASH.fullmatch(digest):
        raise ValueError("Invalid archive digest.")
    return digest


def read_installed_manifest(path: Path) -> PackageManifest:
    """Read display metadata without importing or reading the payload."""
    manifest_path = path / "plugin.json"
    if any(item.is_symlink() for item in (path, path.parent, path.parent.parent, manifest_path)):
        raise ValueError("Plugin metadata cannot be a symbolic link.")
    archive_path = path / "package.zip"
    if archive_path.is_file():
        if archive_path.is_symlink():
            raise ValueError("Plugin archives cannot be symbolic links.")
        try:
            with ZipFile(archive_path) as archive:
                return _manifest(archive.read("plugin.json"))
        except (KeyError, BadZipFile, RuntimeError) as exc:
            raise ValueError("Invalid installed plugin archive.") from exc
    with manifest_path.open("rb") as handle:
        return _manifest(handle.read())


def read_installed_package(path: Path) -> tuple[PackageManifest, dict[str, bytes]]:
    """Return exactly the verified bytes the loader will execute."""
    if (path / "package.zip").is_file():
        assets = {}
        archive = path / "package.zip"
        if any(item.is_symlink() for item in (archive, path, path.parent, path.parent.parent)):
            raise ValueError("Plugin storage cannot contain symbolic links.")
        with _read_archive(archive, assets=assets) as (preview, _):
            if (preview.manifest.id, preview.manifest.version) != (path.parent.name, path.name):
                raise ValueError("Plugin metadata does not match the installed version.")
            return preview.manifest, assets
    manifest = read_installed_manifest(path)
    payload = path / "payload"
    if payload.is_symlink():
        raise ValueError("Plugin payload cannot be a symbolic link.")
    expected_names = {Path(name) for name, _ in manifest.files}
    paths = list(payload.rglob("*"))
    files = {item.relative_to(path) for item in paths if item.is_file()}
    if any(item.is_symlink() for item in paths) or files != expected_names:
        raise ValueError("Installed plugin files do not match the manifest.")
    assets: dict[str, bytes] = {}
    for name, expected in manifest.files:
        data = (path / name).read_bytes()
        if sha256(data).hexdigest() != expected:
            raise ValueError(f"Installed plugin checksum failed: {name}")
        assets[name] = data
    return manifest, assets


class PluginStore:
    """Persist desired configuration; the running registry is never mutated."""

    def __init__(self, root: Path, *, runtime: str | None = None) -> None:
        if runtime not in (None, *NUMERICAL_WORKER_RUNTIMES):
            raise ValueError("Unsupported plugin store runtime.")
        self.root = Path(root)
        self.state_path = self.root / "installed.json"
        self.runtime = runtime
        self.shared_root = None
        shared = shared_plugins_root()
        if shared is not None:
            expected = app_data_root() / ("plugin-workers/background-v1" if runtime else "plugins")
            if self.root == expected:
                self.shared_root = shared / ("workers" if runtime else "packages")

    def _publication_default(self, data: dict[str, dict]) -> None:
        """Enable the installer-supplied panel once, before normal shared discovery."""
        release = PUBLICATION_RELEASE
        old = data.get(release.plugin_id)
        previous = next((p for p in (PUBLICATION_PREVIOUS, PUBLICATION_ORIGINAL)
                         if old and p.version == old["version"]), None)
        if self.runtime is not None or old is not None and (
            previous is None or not old["enabled"]
            or old.get("removed") or old.get("previous") == release.version
        ):
            return
        folder = self.shared_root / release.plugin_id / release.version
        archive = folder / "package.zip"
        if not archive.is_file() or any(p.is_symlink() for p in (self.shared_root, folder.parent, folder, archive)):
            return
        try:
            components = json.loads((host_root() / "toolkit/components.json").read_bytes())
            record = components.get("publication") if isinstance(components, dict) else None
            if not isinstance(record, dict) or record.get("version") != release.version:
                return
            preview = inspect_package(archive)
            if preview.manifest.identity != release or preview.sha256 != record.get("sha256"):
                return
            permissions = PermissionStore(self.root)
            grants = {(part.id, scope) for part in preview.manifest.presentation_contributions
                      for scope in part.access}
            if old is not None:
                # Only migrate a verified bundled predecessor, retaining any denied scopes.
                prior = folder.parent / previous.version
                if (prior.is_symlink() or (prior / "package.zip").is_symlink()
                        or not (prior / "package.zip").is_file()
                        or inspect_package(prior / "package.zip").manifest.identity != previous
                        or not permissions.allowed(previous, TRUSTED_PYTHON)):
                    return
                grants &= permissions.allowed_contributions(previous)
            if permissions.decisions(release) is None:
                permissions.set_allowed_contributions(release, dict.fromkeys(grants, True))
                permissions.set_allowed(release, TRUSTED_PYTHON, True)
            # Save the selection even before deferred UI loading. Subsequent reads
            # must never reinstate permissions the user chose to revoke.
            row = {"version": release.version, "enabled": permissions.allowed(release, TRUSTED_PYTHON)}
            if old is not None:
                row["previous"] = old["version"]
            self._save_state({**data, release.plugin_id: row})
            data[release.plugin_id] = row
        except (OSError, ValueError, RecursionError):
            return  # An unverifiable package stays subject to regular opt-in.

    def _shared_defaults(self, data: dict[str, dict]) -> None:
        """Shared packages never inherit a different user's activation or trust."""
        if self.shared_root is None or not self.shared_root.is_dir():
            return
        self._publication_default(data)
        for folder in self.shared_root.iterdir():
            if folder.name in data or not folder.is_dir() or folder.is_symlink():
                continue
            try:
                ident = _plugin_id(folder.name)
            except ValueError:
                continue
            versions = [p.name for p in folder.iterdir() if _VERSION.fullmatch(p.name)
                        and not p.is_symlink() and (p / "package.zip").is_file()]
            if versions:
                def order(value):
                    core, _, suffix = value.partition("-")
                    return tuple(map(int, core.split("."))), not suffix, suffix
                data[ident] = {"version": max(versions, key=order), "enabled": False}

    def _require_runtime(self, manifest: PackageManifest) -> None:
        if (self.runtime in NUMERICAL_WORKER_RUNTIMES) != (manifest.runtime in NUMERICAL_WORKER_RUNTIMES):
            raise ValueError("This package belongs in a different plugin runtime store.")

    def _read_state(self) -> dict[str, dict]:
        with _STATE_LOCK:
            data = self._saved_state()
            self._shared_defaults(data)
            return data

    def _saved_state(self) -> dict[str, dict]:
        try:
            data = json.loads(self.state_path.read_bytes(), object_pairs_hook=_unique_pairs)
        except FileNotFoundError:
            data = {}
        if not isinstance(data, dict):
            raise ValueError("Invalid plugin configuration.")
        for ident, row in data.items():
            _plugin_id(ident)
            if (
                not isinstance(row, dict)
                or type(row.get("enabled")) is not bool
                or type(row.get("removed", False)) is not bool
            ):
                raise ValueError(f"Invalid configuration for plugin {ident}.")
            _version(row.get("version"))
            if row.get("previous") is not None:
                _version(row["previous"])
            if "discard" in row and (not isinstance(row["discard"], str) or not _HASH.fullmatch(row["discard"])
                                     or not row.get("previous") or row["previous"] == row["version"]):
                raise ValueError(f"Invalid rollback selection for plugin {ident}.")
            if row.get("last_active") is not None:
                _version(row["last_active"])
            digest = row.get("last_active_digest")
            if digest is not None and (not isinstance(digest, str) or not _HASH.fullmatch(digest) or not row.get("last_active")):
                raise ValueError(f"Invalid active release digest for plugin {ident}.")
            history = row.get("history", [])
            if not isinstance(history, list) or len(history) > 128:
                raise ValueError(f"Invalid release history for plugin {ident}.")
            for version in history:
                _version(version)
        return data

    def _save_state(self, data: dict[str, dict]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=self.root, prefix=".installed-", delete=False) as handle:
            temporary = Path(handle.name)
        try:
            temporary.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n", encoding="utf-8")
            os.replace(temporary, self.state_path)
        finally:
            temporary.unlink(missing_ok=True)

    def release_path(self, ident: str, version: str) -> Path:
        return self._release_path(_plugin_id(ident), _version(version))

    def _release_path(self, ident: str, version: str) -> Path:
        folder = self.root / ident
        if self.shared_root is not None and (self.shared_root / ident / version / "package.zip").is_file():
            folder = self.shared_root / ident
        path = folder / version
        if folder.parent.is_symlink() or folder.is_symlink() or path.is_symlink():
            raise ValueError("Plugin release storage cannot contain symbolic links.")
        return path

    def _entry(self, ident: str, row: dict) -> InstalledPlugin:
        return InstalledPlugin(
            ident, row["version"], row["enabled"], row.get("previous"), self._release_path(ident, row["version"]),
            row.get("last_active"), tuple(row.get("history", ())), row.get("last_active_digest"),
        )

    def installed(self) -> tuple[InstalledPlugin, ...]:
        return tuple(self._entry(ident, row) for ident, row in sorted(self._read_state().items())
                     if not row.get("removed"))

    def install(self, path: Path, *, expected_sha256: str, keep_previous=True, before_select=None) -> InstalledPlugin:
        if self.shared_root is not None:
            with _read_archive(path, expected_sha256) as (preview, _):
                self._require_runtime(preview.manifest)
                with _STATE_LOCK:
                    return self._install_shared(path, preview, keep_previous, before_select)
        with _read_archive(path, expected_sha256, store=self) as (preview, staging):
            with _STATE_LOCK:
                return self._install_verified(preview, staging, keep_previous, before_select)

    def _install_shared(self, source: Path, preview: PackagePreview, keep_previous, before_select) -> InstalledPlugin:
        manifest = preview.manifest
        state = self._read_state()
        target = self.shared_root / manifest.id / manifest.version / "package.zip"
        if not target.exists():
            helper = self.shared_root.parent.parent / "RamanPluginInstall.exe"
            result = subprocess.run([str(helper), self.shared_root.name, manifest.id, manifest.version,
                                     preview.sha256, str(source.absolute())], check=False)
            if result.returncode == 1223:
                raise PermissionError("Plugin installation cancelled.")
            if result.returncode != 0 and not target.exists():
                raise OSError(f"Plugin installation failed ({result.returncode}).")
        with _read_archive(target, preview.sha256):
            return self._select_release(manifest, state, keep_previous, before_select)

    def _install_verified(self, preview: PackagePreview, staging: Path, keep_previous, before_select) -> InstalledPlugin:
        manifest = preview.manifest
        state = self._read_state()
        release = self._release_path(manifest.id, manifest.version)
        if release.exists():
            marker = release / ".archive-sha256"
            if marker.is_symlink() or not marker.is_file() or marker.read_text(encoding="ascii") != preview.sha256:
                raise ValueError(f"Plugin {manifest.id} {manifest.version} already exists with different code.")
            read_installed_package(release)
        else:
            release.parent.mkdir(parents=True, exist_ok=True)
            (staging / ".archive-sha256").write_text(preview.sha256, encoding="ascii")
            staging.rename(release)
        return self._select_release(manifest, state, keep_previous, before_select)

    def _select_release(self, manifest: PackageManifest, state: dict[str, dict], keep_previous, before_select) -> InstalledPlugin:
        old = state.get(manifest.id)
        if old is not None and old.get("removed"):
            old = None
        enabled = old is None or old["enabled"]
        if old is not None and old["version"] != manifest.version:
            folder = self._release_path(manifest.id, old["version"])
            if not (folder / "package.zip").is_file() and not (folder / "plugin.json").is_file():
                # The profile can outlive a removed per-user or machine-wide install.
                # Preserve the enable switch, never advertise a missing rollback.
                old = None
        previous = None if old is None else old["version"] if old["version"] != manifest.version else old.get("previous")
        row = {"version": manifest.version, "enabled": enabled, "previous": previous}
        if old is not None:
            if old["version"] == manifest.version:
                row = old.copy()
            elif not keep_previous:
                digest = rollback_digest(folder)
                if digest is not None:
                    row["discard"] = digest
            if old.get("last_active") is not None:
                row["last_active"] = old["last_active"]
            if old.get("last_active_digest") is not None:
                row["last_active_digest"] = old["last_active_digest"]
            if manifest.runtime == LINEAR_MATCH_RUNTIME:
                releases = (old["version"], old.get("previous"), *old.get("history", ()))
                row["history"] = list(dict.fromkeys(
                    version for version in releases if version and version != manifest.version
                ))[:128]
        # A reviewed update commits only after the final package checksum (and
        # any administrator prompt). Raw installs and rollback never copy grants.
        with before_select(manifest) if before_select else nullcontext():
            state[manifest.id] = row
            self._save_state(state)
        return self._entry(manifest.id, row)

    def remember_activation(
        self, entry: InstalledPlugin, *, identity: ReleaseIdentity | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> None:
        with _STATE_LOCK:
            state = self._read_state()
            row = state.get(entry.id)
            if row is None or not row["enabled"] or row.get("removed") or row["version"] != entry.version:
                if self.runtime in NUMERICAL_WORKER_RUNTIMES:
                    raise ValueError("The selected background release changed before activation.")
                return
            if self.runtime in NUMERICAL_WORKER_RUNTIMES:
                if identity is None or (identity.plugin_id, identity.version) != (entry.id, entry.version):
                    raise ValueError("Background activation requires the exact reviewed release identity.")
                manifest, _ = read_installed_package(self._release_path(entry.id, entry.version))
                self._require_runtime(manifest)
                if manifest.identity != identity:
                    raise ValueError("The installed background build changed before activation.")
                if cancelled is not None and cancelled():
                    raise JobCancelled()
                if not PermissionStore(self.root).allowed(identity, TRUSTED_PYTHON):
                    raise ValueError("Trusted Python permission is required for this exact background release.")
                if row.get("last_active_digest") != identity.digest or row.get("last_active") != entry.version:
                    row["last_active"] = entry.version
                    row["last_active_digest"] = identity.digest
                    self._save_state(state)
            elif row.get("last_active") != entry.version:
                row["last_active"] = entry.version
                self._save_state(state)
            if row.get("discard") and row.get("previous") and not row.get("retired"):
                # Grant and activate the new release before retiring its fallback.
                prior = row["previous"]
                folder = self._release_path(entry.id, prior)
                if self.shared_root and folder.parent.parent == self.shared_root:
                    from vibrational_finder.core.app_paths import shared_archive
                    try:
                        shared_archive(self.shared_root.name, entry.id, prior, row["discard"])
                    except (OSError, ValueError):
                        # A declined administrator request means keep the archive.
                        row.pop("discard")
                        self._save_state(state)
                        raise
                row["retired"] = True
                self._save_state(state)

    def finish_retirements(self, registry):
        """A frontend loading only live panels must not promote a failed or partial build."""
        for ident, row in self._read_state().items():
            if row.get("discard") and not row.get("retired") and registry.installed_version(ident) == row["version"]:
                self.remember_activation(self._entry(ident, row))
                self.cleanup_inactive()

    def set_enabled(self, plugin_id: str, enabled: bool) -> None:
        with _STATE_LOCK:
            state = self._read_state()
            state[_plugin_id(plugin_id)]["enabled"] = bool(enabled)
            self._save_state(state)

    def rollback(self, plugin_id: str) -> None:
        plugin_id = _plugin_id(plugin_id)
        with _STATE_LOCK:
            row = self._read_state()[plugin_id]
            entry = self._entry(plugin_id, row)
            download = entry.previous and not self._release_path(plugin_id, entry.previous).exists()
        if download and row.get("discard"):
            from .retention import restore_missing
            restore_missing(self, entry, row["discard"])
            return
        with _STATE_LOCK:
            state = self._read_state()
            row = state[plugin_id]
            previous = row.get("previous")
            if not previous:
                raise ValueError("No previous version to restore.")
            manifest, _ = read_installed_package(self._release_path(plugin_id, previous))
            self._require_runtime(manifest)
            row["version"], row["previous"] = previous, row["version"]
            row.pop("discard", None)
            row.pop("retired", None)
            self._save_state(state)

    def uninstall(self, plugin_id: str) -> None:
        plugin_id = _plugin_id(plugin_id)
        with _STATE_LOCK:
            state = self._read_state()
            row = state[plugin_id]
            PermissionStore(self.root).forget_plugin(plugin_id)
            row["removed"] = True
            self._save_state(state)
            # Legacy Python plugins may still import files from their installed
            # folders. Background workers already own detached source bytes.
            if self.runtime in NUMERICAL_WORKER_RUNTIMES:
                try:
                    self._clean_release_files(plugin_id, set())
                except (OSError, ValueError) as exc:
                    raise OSError(f"The plugin was removed, but its release files could not be deleted: {exc}") from exc

    def _clean_release_files(self, plugin_id: str, keep: set[str]) -> None:
        # Removal is per profile. Never delete code shared with other accounts.
        root = self.root / plugin_id
        if self.root.is_symlink() or root.resolve() != system_path(root.absolute()):
            raise ValueError("Plugin release storage cannot contain symbolic links.")
        if not root.is_dir():
            return
        for release in root.iterdir():
            if (release.name in keep or not _VERSION.fullmatch(release.name) or not release.is_dir()
                    or release.resolve() != system_path(release.absolute())):
                continue
            marker = release / ".archive-sha256"
            if (marker.is_symlink() or not marker.is_file() or marker.stat().st_size != 64
                    or not _HASH.fullmatch(marker.read_text(encoding="ascii"))):
                continue
            try:
                manifest = read_installed_manifest(release)
                self._require_runtime(manifest)
            except (FileNotFoundError, ValueError):
                continue  # Do not delete unrecognized or ambiguous directories.
            if (manifest.id, manifest.version) != (plugin_id, release.name):
                continue
            shutil.rmtree(release)

    def cleanup_inactive(self) -> tuple[tuple[str, str], ...]:
        """Remove unused local releases after loading the selected builds."""
        errors: list[tuple[str, str]] = []
        with _STATE_LOCK:
            for plugin_id, row in self._read_state().items():
                keep = set() if row.get("removed") else {version for version in (
                    row["version"], row.get("previous"), row.get("last_active"), *row.get("history", ()),
                ) if version}
                if row.get("retired") and row.get("previous") not in (row["version"], row.get("last_active")):
                    keep.discard(row.get("previous"))
                try:
                    self._clean_release_files(plugin_id, keep)
                    if plugin_id == "amcr-qe" and self.root == app_data_root() / "plugins":
                        self._clean_amcr_runtime(row)
                except (OSError, ValueError) as exc:
                    errors.append((plugin_id, f"Could not remove plugin files: {exc}"))
        return tuple(errors)

    @staticmethod
    def _clean_amcr_runtime(row: dict) -> None:
        """Retire only the old Windows solver caches, outside AMCR's saved results."""
        profile = app_data_root().resolve()
        root = profile / "amcr" / "runtime"
        if not root.is_dir() or root.resolve() != root:
            return
        keep = () if row.get("removed") else (row["version"], row.get("last_active"))
        for folder in root.iterdir():
            match = _AMCR_RUNTIME_DIR.fullmatch(folder.name)
            if not match or match[1] in keep or not folder.is_dir() or folder.resolve() != folder:
                continue
            retired = root / f".retired-{match[1]}"
            receipt = root / f"{retired.name}.cleanup"
            if folder == retired:
                if not receipt.is_file() or receipt.is_symlink():
                    continue
                shutil.rmtree(folder)
                receipt.unlink()
                continue
            abi_folders = tuple(folder.iterdir())
            if not abi_folders or any(
                not re.fullmatch(r"cp31[1-4]", abi.name) or not abi.is_dir() or abi.resolve() != abi
                for abi in abi_folders
            ):
                continue
            if retired.exists() or retired.is_symlink() or any(
                not (abi / "VERSION.txt").is_file() or not (abi / "lib" / "pw.exe").is_file()
                for abi in abi_folders
            ):
                continue
            receipt.touch(exist_ok=False)
            try:
                folder.rename(retired)
            except OSError:
                receipt.unlink(missing_ok=True)
                raise
            shutil.rmtree(retired)
            receipt.unlink()
