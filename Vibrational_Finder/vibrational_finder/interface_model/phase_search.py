"""Phase search settings shared by desktop clients and persisted with the project."""

from configparser import ConfigParser, Error as ConfigError
from dataclasses import asdict
import os

from vibrational_finder.core.app_paths import app_data_root
from vibrational_finder.core.release_identity import ReleaseIdentity
from vibrational_finder.metadata import APP_NAME
from vibrational_finder.plugin_api.frontend import PhaseSearchOptions


MATCH_BAND_SOURCE_LABELS = {"automatic": "Automatic band detection", "confirmed": "Confirmed bands"}
PEAK_PRIORITY_LABELS = {"off": "Off", "position": "Peak positions", "intensity": "Measured intensity"}


def ranking_release(key):
    return ReleaseIdentity(*key.split(":")) if key else None


def validate_options(values):
    options = PhaseSearchOptions(**values)
    if options.band_source not in MATCH_BAND_SOURCE_LABELS or options.peak_priority not in PEAK_PRIORITY_LABELS:
        raise ValueError("Invalid phase search settings.")
    if not isinstance(options.match_ranker, str):
        raise ValueError("Invalid Match ranker.")
    ranking_release(options.match_ranker)
    return options


def read_options(project):
    if project.ui.phase_search_options:
        try:
            return validate_options(project.ui.phase_search_options)
        except (TypeError, ValueError):
            return PhaseSearchOptions()

    # Older versions kept these values in the Qt workspace preferences.
    path = app_data_root() / "settings" / "qt" / (APP_NAME if os.name == "nt" else "IRRamanPhaseFinder") / "Standalone.ini"
    parser = ConfigParser(interpolation=None)
    try:
        parser.read(path, encoding="utf-8-sig")
        group = parser["auto_search"] if parser.has_section("auto_search") else {}
        return validate_options({
            "band_source": group.get("match_band_source", "automatic"),
            "peak_priority": group.get("raman_peak_priority", "off"),
            "match_ranker": group.get("match_ranker", ""),
        })
    except (OSError, ValueError, TypeError, ConfigError):
        return PhaseSearchOptions()


def store_options(document, values):
    options = validate_options(values)
    saved = asdict(options)
    if document.state.ui.phase_search_options != saved:
        document.state.ui.phase_search_options = saved
        document.mark_changed()
    return options


def ranker_choices():
    from vibrational_finder.plugins.match_ranker import local_match_rankers

    try:
        return tuple((item.identity.key, f"{item.name} {item.identity.version}")
                     for item in local_match_rankers().available())
    except (OSError, ValueError, RecursionError):
        return ()
