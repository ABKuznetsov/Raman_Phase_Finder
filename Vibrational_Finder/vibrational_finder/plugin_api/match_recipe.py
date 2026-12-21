"""Detached, exact declarations of optional preprocessing for custom Match."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from math import isfinite
import re
from types import MappingProxyType

from .background import MethodRef


_PLUGIN_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
_METHOD_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,119}")
_VERSION = re.compile(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}(?:-[a-zA-Z0-9-]{1,30})?")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_PARAMETER_ID = re.compile(r"[a-zA-Z_][a-zA-Z_0-9]{0,63}")
_METHOD_FIELDS = {"plugin_id", "contribution_id", "version", "digest", "contract_version"}


@dataclass(frozen=True, slots=True)
class MatchRecipeStep:
    """Request one known method release without locating or activating it."""

    method: MethodRef
    parameters: Mapping[str, int | float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        method = self.method
        if type(method) is not MethodRef or any(
            type(value) is not str or pattern.fullmatch(value) is None for value, pattern in (
                (method.plugin_id, _PLUGIN_ID), (method.contribution_id, _METHOD_ID), (method.version, _VERSION),
            )
        ) or type(method.contract_version) is not int or method.contract_version < 1:
            raise ValueError("A Match recipe step requires an exact method identity and contract version.")
        if method.plugin_id == "raman":
            if not method.contribution_id.startswith("raman.") or method.digest is not None:
                raise ValueError("A built-in Match recipe method needs the Raman namespace and no digest.")
        elif (method.contribution_id.startswith("raman.") or type(method.digest) is not str
              or _DIGEST.fullmatch(method.digest) is None):
            raise ValueError("An external Match recipe method must pin an exact release digest.")
        if not isinstance(self.parameters, Mapping) or len(self.parameters) > 32:
            raise ValueError("Match recipe steps may declare at most 32 named numeric parameters.")
        parameters = {}
        for key, value in self.parameters.items():
            if (type(key) is not str or _PARAMETER_ID.fullmatch(key) is None
                    or type(value) not in (int, float)):
                raise ValueError("Match recipe parameters must be named finite numbers.")
            try:
                valid = isfinite(value)
            except OverflowError:
                valid = False
            if not valid:
                raise ValueError("Match recipe parameters must be named finite numbers.")
            parameters[key] = value
        object.__setattr__(self, "parameters", MappingProxyType(parameters))


@dataclass(frozen=True, slots=True)
class MatchRecipe:
    """Optional host-run baseline correction, smoothing and band detection, in that order."""

    smoothing: MatchRecipeStep | None = None
    band_detection: MatchRecipeStep | None = None
    baseline: MatchRecipeStep | None = None

    def __post_init__(self) -> None:
        steps = (self.baseline, self.smoothing, self.band_detection)
        if any(value is not None and type(value) is not MatchRecipeStep for value in steps):
            raise ValueError("Match recipe operations must be typed steps.")


def parse_match_recipe(raw: object) -> MatchRecipe:
    """Read an exact recipe manifest object; a missing operation is omitted, not null."""
    if not isinstance(raw, dict) or set(raw) - {"baseline", "smoothing", "band_detection"}:
        raise ValueError("A Match recipe must be an object declaring only baseline, smoothing and/or band detection.")
    steps = {}
    for kind, step in raw.items():
        if not isinstance(step, dict) or set(step) != {"method", "parameters"}:
            raise ValueError("A Match recipe step requires method and parameters objects.")
        method = step["method"]
        if not isinstance(method, dict) or set(method) != _METHOD_FIELDS or not isinstance(step["parameters"], dict):
            raise ValueError("A Match recipe step requires exact method fields and a numeric parameter object.")
        steps[kind] = MatchRecipeStep(MethodRef(**method), step["parameters"])
    return MatchRecipe(**steps)
