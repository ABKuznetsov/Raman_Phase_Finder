"""Detached work for the main window's preview-and-Apply Background lane."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from vibrational_finder.plugin_api.background import BackgroundResult, MethodRef, Scalar, SpectrumView
from vibrational_finder.services.core_background import prepare_background

if TYPE_CHECKING:
    from vibrational_finder.plugin_host.background_releases import BackgroundReleases


@dataclass(frozen=True, slots=True)
class NativeBackgroundRequest:
    document_id: int
    project_id: int
    generation: object
    spectrum_id: str
    processing_revision: int
    input_digest: str
    spectrum: SpectrumView
    method: MethodRef
    parameters: Mapping[str, Scalar]
    releases: BackgroundReleases | None = None
    cursor: object = None


@dataclass(frozen=True, slots=True)
class NativeBackgroundOutcome:
    request: NativeBackgroundRequest
    result: BackgroundResult
    operation: object


class NativeBackgroundWork:
    def __init__(self, apply: Callable[[NativeBackgroundOutcome], bool]) -> None:
        self.apply_if_current = apply

    def run(self, request: NativeBackgroundRequest) -> NativeBackgroundOutcome:
        outcome = prepare_background(request, request.method, request.parameters, request.releases)
        return NativeBackgroundOutcome(request, outcome.result, outcome.operation)
