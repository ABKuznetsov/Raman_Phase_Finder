"""Spectrum-to-spectrum workflow methods with exact release identities."""

from __future__ import annotations

from dataclasses import dataclass, replace
from math import isfinite
from typing import TYPE_CHECKING

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.metadata import METHOD_VERSION
from vibrational_finder.plugin_api.artifacts import ArtifactDiagnostics, SpectrumResult, validate_artifact_parameters
from vibrational_finder.plugin_api.background import MethodRef, SpectrumView, normalize_parameters
from vibrational_finder.plugin_api.common import Parameters
from vibrational_finder.plugin_api.processing import TRANSFORM_SLOT, TransformRequest, TransformResult
from vibrational_finder.plugin_host.pipeline_processing import ProcessingPipelineResult

if TYPE_CHECKING:
    from vibrational_finder.plugin_host.analysis_dispatch import AnalysisDispatcher, AnalysisMethod


NATIVE_NORMALIZATION = MethodRef("raman", "raman.transform.normalize.max", METHOD_VERSION, None)


def _normalize_max(spectrum: SpectrumView) -> TransformResult:
    import numpy as np

    from vibrational_finder.preprocessing import normalize_y

    offset = min(spectrum.y)
    span = max(spectrum.y) - offset
    if not isfinite(span):
        raise ValueError("The intensity range is too large for maximum normalization.")
    # Finder's Maximum mode shifts the minimum to zero before scaling. With
    # no span it still shifts the trace, but leaves its intensity units intact.
    y = tuple(normalize_y(np.asarray(spectrum.y, dtype=float), "max").tolist())
    result = replace(spectrum, y=y, y_unit="relative" if span else spectrum.y_unit)
    warnings = () if span else ("The intensity range is zero; the spectrum was shifted to zero without scaling.",)
    return TransformResult(result, {"mode": "max", "offset": offset, "scale": span}, warnings)


@dataclass(frozen=True, slots=True)
class TransformPipelineMethod:
    method: MethodRef
    label: str
    provider: AnalysisMethod | None = None

    @property
    def slot(self) -> str:
        return TRANSFORM_SLOT

    @property
    def inputs(self) -> dict[str, str]:
        return {"spectrum": "spectrum"}

    @property
    def outputs(self) -> dict[str, str]:
        return {"transformed": "spectrum"}

    def normalize(self, parameters: Parameters) -> Parameters:
        values = validate_artifact_parameters(parameters)
        if self.provider is not None:
            if self.provider.slot != self.slot or self.provider.method != self.method:
                raise ValueError("The selected provider does not match the transform method.")
            return validate_artifact_parameters(normalize_parameters(self.provider.parameters, values))
        if self.method != NATIVE_NORMALIZATION:
            raise ValueError("The exact built-in spectrum transform is not available.")
        if values:
            raise ValueError("Built-in maximum normalization does not accept parameters.")
        return values

    def execute(
        self, spectrum: SpectrumView, parameters: Parameters, analysis: AnalysisDispatcher,
    ) -> ProcessingPipelineResult:
        checkpoint()
        values = self.normalize(parameters)
        request = TransformRequest(spectrum, values)
        if self.provider is None:
            from vibrational_finder.plugin_host.analysis_dispatch import validate_transform_input, validate_transform_result

            validate_transform_input(request)
            result = _normalize_max(spectrum)
            validate_transform_result(request, result)
            backend = "vibrational_finder.preprocessing.normalize_y"
        else:
            result = analysis.run(self.provider, request, for_desktop=True)
            backend = self.method.contribution_id
        checkpoint()
        if not isinstance(result, TransformResult):
            raise ValueError("The method did not return a spectrum transform result.")
        return ProcessingPipelineResult(
            (("transformed", "Transformed spectrum", SpectrumResult(result.spectrum)),), values,
            ArtifactDiagnostics(backend, self.method.version, result.warnings),
            validate_artifact_parameters(result.effective_parameters),
        )
