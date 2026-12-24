"""One background execution path for Qt, Tk and headless workflows."""
from vibrational_finder.core.scientific_options import ARPLS_METHOD
from vibrational_finder.plugin_api.background import BASELINE_SLOT
from vibrational_finder.services.numerical_processing_work import NumericalPreviewRequest, NumericalPreviewWork


def prepare_background(request, method, parameters, releases=None):
    from vibrational_finder.core.models import SignalKind

    values = dict(parameters)
    if method == ARPLS_METHOD:
        values.pop("mode", None)
    worker = NumericalPreviewRequest(
        request.generation, request.spectrum_id, request.processing_revision, request.input_digest,
        request.spectrum, SignalKind.RAMAN, BASELINE_SLOT, method, values, releases, cursor=request.cursor)
    return NumericalPreviewWork.run(worker, recorded_parameters=parameters)
