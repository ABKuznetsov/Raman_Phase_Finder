"""Shared labels and plotting data for browsing Raman references."""

from dataclasses import dataclass
from math import isfinite

from vibrational_finder.interface_model.language import tr
from vibrational_finder.plugin_api.data import ReferenceCard, ReferenceSearchRequest
from vibrational_finder.services.reference_card_io import is_raman_shift_unit

ENABLED_REFERENCE_SOURCES = "enabled"
ENABLED_REFERENCE_SOURCES_LABEL = "Enabled databases"
REFERENCE_PAGE_SIZE = 200
REFERENCE_PREVIEW_COLOR = "#287bb8"


def reference_query(text, element_states):
    return ReferenceSearchRequest(
        text=text.strip(), limit=REFERENCE_PAGE_SIZE,
        required_elements=frozenset(key for key, value in element_states.items() if value == "required"),
        excluded_elements=frozenset(key for key, value in element_states.items() if value == "excluded"),
    )


@dataclass(frozen=True, slots=True)
class ReferencePreview:
    profiles: tuple[tuple[tuple[float, ...], tuple[float, ...]], ...]
    positions: tuple[float, ...]


def reference_preview(card: ReferenceCard) -> ReferencePreview:
    profiles = []
    for profile in card.profiles:
        trace = profile.spectrum
        if trace is None or not trace.x or not is_raman_shift_unit(trace.x_unit):
            continue
        low = min(trace.y)
        span = max(trace.y) - low or 1.0
        profiles.append((trace.x, tuple((y - low) / span for y in trace.y)))
    return ReferencePreview(tuple(profiles), tuple(line.band.position for line in card.bands))


def reference_preview_y(values, observed_y):
    """Scale the relative profile onto the intensity axis of the experiment."""
    finite = [y for y in observed_y if isfinite(y)]
    if not finite:
        return values
    low, high = min(finite), max(finite)
    span = (high - low) or 1.
    return tuple(low + y * span for y in values)


def reference_card_text(card: ReferenceCard | None, warnings=()) -> str:
    if card is None:
        return tr("Choose a reference to see its lines.")
    positions = ", ".join(f"{line.band.position:g}" for line in card.bands)
    laser = card.conditions.laser_nm if card.conditions else None
    provenance = tuple(dict.fromkeys(
        " · ".join(filter(None, (source.database, source.record_id, source.citation)))
        for source in card.sources
    ))
    return "\n\n".join(dict.fromkeys(filter(None, (
        card.name, card.formula, f"{laser:g} {tr('nm')}" if laser is not None else None,
        f"{positions} cm⁻¹" if positions else tr("No reference lines"),
        card.origin, card.citation, card.doi, *provenance, card.notes, *(tr(message) for message in warnings),
    ))))
