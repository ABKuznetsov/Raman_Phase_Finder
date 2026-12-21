"""Evaluate approved typed peak shapes on a caller-selected physical grid."""

from __future__ import annotations

from dataclasses import dataclass
from math import isclose, isfinite
from numbers import Real

from vibrational_finder.cancellation import JobCancelled, checkpoint
from vibrational_finder.core.app_paths import app_data_root
from vibrational_finder.plugin_api.background import Scalar
from vibrational_finder.plugin_api.common import ComputeContext
from vibrational_finder.plugin_api.processing import PEAK_SHAPE_SLOT, PeakShapeRequest, PeakShapeResult
from vibrational_finder.plugin_host.compute_context import HostComputeContext
from vibrational_finder.plugins import PluginRegistry, RegisteredContribution, get_registry
from vibrational_finder.plugins.installed_loader import (
    approved_contribution, enabled_plugin_ids, require_active_contribution,
)
from vibrational_finder.plugins.package_store import PluginStore


_MAX_GRID_POINTS = 2_000_000


def _finite(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError(f"{label} must be finite numbers.")
    try:
        converted = float(value)
    except OverflowError as exc:
        raise ValueError(f"{label} must be finite numbers.") from exc
    if not isfinite(converted):
        raise ValueError(f"{label} must be finite numbers.")
    return converted


def _freeze_request(request: PeakShapeRequest) -> PeakShapeRequest:
    if not isinstance(request, PeakShapeRequest):
        raise ValueError("A typed peak evaluation needs a PeakShapeRequest.")
    if not isinstance(request.x, (tuple, list)) or not 1 <= len(request.x) <= _MAX_GRID_POINTS:
        raise ValueError("Choose a nonempty one-dimensional peak evaluation grid.")
    if not isinstance(request.x_unit, str) or len(request.x_unit) > 80 or (
        request.x_unit and not request.x_unit.isprintable()
    ):
        raise ValueError("Peak coordinate units must be text.")
    center = _finite(request.center, "Peak center")
    fwhm = _finite(request.fwhm, "Peak width")
    if fwhm <= 0:
        raise ValueError("Peak width must be positive.")
    if len(request.parameters) > 32:
        raise ValueError("Too many peak parameters.")
    parameters: dict[str, Scalar] = {}
    for name, value in request.parameters.items():
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 120 or not name.isprintable():
            raise ValueError("Peak parameters need a text name.")
        if type(value) is bool or (type(value) is str and len(value) <= 1024):
            parameters[name] = value
        elif type(value) in (int, float):
            _finite(value, "Peak parameter values")
            parameters[name] = value
        else:
            raise ValueError("Peak parameters need finite scalar values.")
    return PeakShapeRequest(
        tuple(_finite(value, "Peak grid coordinates") for value in request.x),
        request.x_unit, center, fwhm, parameters,
    )


@dataclass(frozen=True, slots=True)
class TypedPeakShape:
    """A pinned provider, usable only while this registration and grant remain active."""

    entry: RegisteredContribution
    registry: PluginRegistry
    store: PluginStore

    def evaluate(self, request: PeakShapeRequest, *, context: ComputeContext | None = None) -> PeakShapeResult:
        """Return one normalized height per coordinate, in the same order."""
        if self.entry.contribution.slot != PEAK_SHAPE_SLOT:
            raise ValueError("This contribution is not a typed peak shape.")
        checked = _freeze_request(request)
        context = HostComputeContext() if context is None else context
        checkpoint()
        if context.is_cancelled():
            raise JobCancelled()
        require_active_contribution(self.entry, self.registry, self.store)
        try:
            result = self.entry.contribution.implementation(checked, context)
        except JobCancelled:
            raise
        except (Exception, SystemExit) as exc:
            raise ValueError(f"{self.entry.contribution.label} could not evaluate this peak.") from exc
        if (not isinstance(result, PeakShapeResult) or not isinstance(result.y, (tuple, list))
                or len(result.y) != len(checked.x)):
            raise ValueError("The peak provider must return one value for each input coordinate.")
        values = tuple(_finite(value, "Peak heights") for value in result.y)
        for coordinate, height in zip(checked.x, values, strict=True):
            if not 0 <= height <= 1 or (
                coordinate == checked.center and not isclose(height, 1, rel_tol=0.0, abs_tol=1e-12)
            ):
                raise ValueError("The peak provider must return a nonnegative, unit-height profile.")
        checkpoint()
        if context.is_cancelled():
            raise JobCancelled()
        require_active_contribution(self.entry, self.registry, self.store)
        return PeakShapeResult(values)


def list_typed_peak_shapes(
    *, registry: PluginRegistry | None = None, store: PluginStore | None = None,
) -> tuple[TypedPeakShape, ...]:
    registry = get_registry() if registry is None else registry
    entries = registry.contributions(PEAK_SHAPE_SLOT)
    if not entries:
        return ()
    store = PluginStore(app_data_root() / "plugins") if store is None else store
    enabled = enabled_plugin_ids(store)
    return tuple(TypedPeakShape(entry, registry, store) for entry in entries
                 if approved_contribution(entry, store, enabled))
