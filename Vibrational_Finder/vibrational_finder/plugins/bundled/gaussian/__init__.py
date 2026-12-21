import numpy as np

from vibrational_finder.plugins import Contribution, PEAK_SHAPE, Plugin
from vibrational_finder.plugins.peak_shapes import GAUSSIAN_ID, GAUSSIAN_VERSION, PeakShape


def _gaussian(distance, _parameters):
    value = np.exp(-0.5 * distance**2)
    return value, -distance * value, ()


PLUGIN = Plugin("raman-gaussian", GAUSSIAN_VERSION, (
    Contribution(PEAK_SHAPE, GAUSSIAN_ID, "Gaussian", PeakShape(_gaussian)),
))
