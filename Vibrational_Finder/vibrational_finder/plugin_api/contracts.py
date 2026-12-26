"""Discover the proposed slot interfaces without importing the plugin host."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

from . import analysis, custom_analysis, data, frontend, processing, ui, workflow
from .background import BASELINE_SLOT
from .search import STAGES


@dataclass(frozen=True, slots=True)
class SlotContract:
    id: str
    interface: type[object]
    kind: Literal["provider", "declaration"]
    version: int = 1


_CONTRACTS = (
    *(SlotContract(slot, cls, "provider") for slot, (cls, _) in STAGES.items()),
    SlotContract(data.IMPORTER_SLOT, data.Importer, "provider"),
    SlotContract(data.REFERENCE_SOURCE_SLOT, data.ReferenceSource, "provider"),
    SlotContract(data.REFERENCE_CODEC_SLOT, data.ReferenceCodec, "provider"),
    SlotContract(BASELINE_SLOT, processing.BaselineProvider, "provider"),
    SlotContract(processing.SMOOTHING_SLOT, processing.SmoothingProvider, "provider"),
    SlotContract(processing.TRANSFORM_SLOT, processing.TransformProvider, "provider"),
    SlotContract(processing.BAND_DETECTION_SLOT, processing.BandDetectionProvider, "provider"),
    SlotContract(processing.PEAK_SHAPE_SLOT, processing.PeakShapeProvider, "provider"),
    SlotContract(analysis.MATCH_SLOT, analysis.MatchProvider, "provider"),
    SlotContract(analysis.GAIN_SLOT, analysis.GainProvider, "provider"),
    SlotContract(analysis.DECONVOLUTION_SLOT, analysis.DeconvolutionProvider, "provider"),
    SlotContract(analysis.QUANTIFICATION_SLOT, analysis.QuantificationProvider, "provider"),
    SlotContract(custom_analysis.CUSTOM_SLOT, custom_analysis.CustomAnalysisProvider, "provider"),
    SlotContract(ui.UI_PANEL_SLOT, ui.PanelDescriptor, "declaration"),
    SlotContract(ui.UI_ACTION_SLOT, ui.ActionDescriptor, "declaration"),
    SlotContract(ui.UI_MENU_SLOT, ui.MenuDescriptor, "declaration"),
    SlotContract(ui.UI_PLOT_LAYER_SLOT, ui.PlotLayerDescriptor, "declaration"),
    SlotContract(ui.UI_WORKSPACE_SLOT, ui.WorkspaceDescriptor, "declaration"),
    SlotContract(frontend.FRONTEND_SLOT, frontend.FrontendProvider, "provider"),
    SlotContract(data.EXPORT_FORMAT_SLOT, data.Exporter, "provider"),
    SlotContract(workflow.PIPELINE_SLOT, workflow.PipelineDefinition, "declaration"),
)

# Discovery metadata, not a list of supported or permitted runtime slots.
SLOT_CONTRACTS: Mapping[str, SlotContract] = MappingProxyType({item.id: item for item in _CONTRACTS})
