"""One revision-checked band detection proposal for desktop and detached hosts."""

from dataclasses import asdict, dataclass

from vibrational_finder.band_controller import BandController
from vibrational_finder.band_plot import measured_band_options, project_measured_bands
from vibrational_finder.core.models import SignalKind
from vibrational_finder.interface_model.language import tr
from vibrational_finder.interface_model.processing import preview_parameters, processing_section
from vibrational_finder.plugin_api.common import ArtifactRef
from vibrational_finder.plugin_api.plot_bands import BandDetectionPreviewView
from vibrational_finder.plugin_api.processing import BAND_DETECTION_SLOT, BandDetectionResult
from vibrational_finder.plugin_host.background_history import background_input_digest, spectrum_view_for_background
from vibrational_finder.services.numerical_processing_work import (
    NumericalPreviewOutcome, NumericalPreviewRequest, as_project_bands, builtin_method,
)


STALE_BAND_PREVIEW = "The spectrum or project changed. Preview again."


def band_detection_choice(kind, parameters, method=None):
    if method is not None:
        return method, parameters
    options = preview_parameters(processing_section("bands"), parameters)
    if kind is not SignalKind.RAMAN:
        options["fit_peaks"] = False
    return builtin_method(BAND_DETECTION_SLOT, options)


def band_request_is_current(request, document):
    return (request.slot == BAND_DETECTION_SLOT and request.generation is document._generation
            and request.document_revision == document.revision
            and request.spectrum_id == document.state.active_spectrum_key)


def validate_band_request(request, document):
    if not band_request_is_current(request, document):
        raise ValueError(tr(STALE_BAND_PREVIEW))
    spectrum = document.active_spectrum()
    profile = document.state.profile_states.get(request.spectrum_id)
    if (spectrum is None or spectrum.kind is not request.kind
            or request.processing_revision != (profile.processing.revision if profile else 0)
            or background_input_digest(spectrum_view_for_background(spectrum)) != request.input_digest):
        raise ValueError(tr(STALE_BAND_PREVIEW))
    if request.releases is not None and request.releases.resolve(request.method).spec.slot != BAND_DETECTION_SLOT:
        raise ValueError(tr("This processing method is unavailable."))


@dataclass(frozen=True, slots=True)
class BandDetectionPreview:
    request: NumericalPreviewRequest
    result: BandDetectionResult

    @classmethod
    def from_outcome(cls, outcome: NumericalPreviewOutcome):
        if outcome.request.slot != BAND_DETECTION_SLOT or not isinstance(outcome.result, BandDetectionResult):
            raise ValueError("The preview returned the wrong type of result.")
        return cls(outcome.request, outcome.result)

    @property
    def view(self) -> BandDetectionPreviewView:
        return BandDetectionPreviewView(
            ArtifactRef("spectrum", self.request.spectrum_id), self.result.bands, self.result.warnings,
        )

    @property
    def message(self) -> str:
        count = len(self.result.bands)
        summary = (tr("Found measured bands: {count}").format(count=count) if count else
                   tr("No bands found. Apply to clear the current measured bands."))
        return " · ".join((summary, *self.result.warnings))

    @property
    def applied_message(self) -> str:
        summary = tr("Applied measured bands: {count}").format(count=len(self.result.bands))
        return " · ".join((summary, *self.result.warnings))

    def plot(self, traces, settings, *, plot_node=None):
        owner = self.request.spectrum_id
        return project_measured_bands(
            (trace for trace in traces if trace[0] == owner),
            {owner: as_project_bands(self.result, self.request.method)}, preview=True,
            plot_node=plot_node, **measured_band_options(settings, inspect=True),
        )

    def validate(self, document) -> None:
        validate_band_request(self.request, document)

    def apply(self, document):
        self.validate(document)
        BandController(document).replace_detected(
            self.request.spectrum_id, as_project_bands(self.result, self.request.method),
            detection={"method": asdict(self.request.method), "parameters": dict(self.request.parameters),
                       "input_digest": self.request.input_digest, "warnings": list(self.result.warnings)},
        )
        return self.applied_message
