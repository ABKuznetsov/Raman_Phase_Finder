"""Host-selected spectrum files and snapshots for approved data-format plugins."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields
from math import isfinite
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from vibrational_finder.cancellation import JobCancelled, checkpoint, current_cancel_event
from vibrational_finder.core.app_paths import app_data_root
from vibrational_finder.core.models import SignalKind
from vibrational_finder.models import ObservedSpectrum, SpectralBand
from vibrational_finder.plugin_api.background import SpectrumView
from vibrational_finder.plugin_api.common import BandView
from vibrational_finder.plugin_api.data import (
    EXPORT_FORMAT_SLOT, IMPORTER_SLOT, ExportArtifact, ExportRequest, ExportSnapshot, ExportSpectrum,
    ImportedSpectrum, ImportRequest, ImportResult, MeasurementConditions, MeasurementMetadata,
)
from vibrational_finder.plugins import PluginRegistry, RegisteredContribution, get_registry
from vibrational_finder.plugins.installed_loader import (
    approved_contribution, enabled_plugin_ids, require_active_contribution,
)
from vibrational_finder.plugins.package_store import PluginStore
from vibrational_finder.project_import_commands import ParsedMeasurement, ParsedMeasurements


_MAX_FILE_BYTES = 64 * 1024 * 1024
_MAX_SPECTRA = 1024
_MAX_POINTS = 2_000_000
_NUMERIC_CONDITIONS = frozenset({"laser_nm", "temperature_K", "laser_power_mW", "integration_time_s"})


class _Context:
    def is_cancelled(self) -> bool:
        event = current_cancel_event.get()
        return event is not None and event.is_set()

    def report_progress(self, completed: int, total: int | None = None, message: str = "") -> None:
        checkpoint()


def _text(value: object, maximum: int = 1024) -> str:
    if not isinstance(value, str) or "\x00" in value or len(value) > maximum:
        raise ValueError("Invalid text in the plugin's result.")
    return value


def _warnings(values: tuple[str, ...]) -> tuple[str, ...]:
    if len(values) > 128:
        raise ValueError("The plugin returned too many warnings.")
    return tuple(_text(value) for value in values)


def _import_metadata(metadata: MeasurementMetadata | None) -> tuple[tuple[str, str], ...]:
    if metadata is None:
        return ()
    if not isinstance(metadata, MeasurementMetadata):
        raise ValueError("The importer returned invalid measurement metadata.")
    values = [
        (field.name, _text(value))
        for field in fields(MeasurementMetadata) if field.name != "conditions"
        if (value := getattr(metadata, field.name)) is not None
    ]
    if metadata.conditions is not None:
        if not isinstance(metadata.conditions, MeasurementConditions):
            raise ValueError("The importer returned invalid acquisition conditions.")
        for field in fields(MeasurementConditions):
            value = getattr(metadata.conditions, field.name)
            if value is None:
                continue
            if field.name in _NUMERIC_CONDITIONS:
                if type(value) not in (int, float) or not isfinite(value):
                    raise ValueError("The importer returned an invalid acquisition value.")
                values.append((field.name, str(value)))
            else:
                values.append((field.name, _text(value)))
    return tuple(values)


def _export_metadata(values: Mapping[str, str]) -> MeasurementMetadata | None:
    data = {
        field.name: value for field in fields(MeasurementMetadata) if field.name != "conditions"
        if isinstance((value := values.get(field.name)), str)
    }
    conditions: dict[str, str | float] = {}
    for field in fields(MeasurementConditions):
        value = values.get(field.name)
        if not isinstance(value, str):
            continue
        if field.name in _NUMERIC_CONDITIONS:
            try:
                number = float(value)
            except ValueError:
                continue
            if isfinite(number):
                conditions[field.name] = number
        else:
            conditions[field.name] = value
    if conditions:
        data["conditions"] = MeasurementConditions(**conditions)
    return MeasurementMetadata(**data) if data else None


def snapshot_for_export(
    spectrum: ObservedSpectrum, revision: int, *, metadata: Mapping[str, str], bands: Sequence[SpectralBand],
) -> ExportSnapshot:
    """Detach the selected view and declared metadata, without paths or project handles."""
    return ExportSnapshot(spectra=(ExportSpectrum(
        spectrum.id, revision,
        SpectrumView(tuple(spectrum.x), tuple(spectrum.y), spectrum.x_unit, spectrum.y_unit),
        name=spectrum.name or None, metadata=_export_metadata(metadata),
        bands=tuple(BandView(
            band.position, band.intensity, band.width, mode=band.mode or None,
            vibration=band.assignment or None, prominence=band.prominence, confidence=band.confidence,
        ) for band in bands),
    ),))


@dataclass(frozen=True, slots=True)
class PluginDataFormat:
    entry: RegisteredContribution
    registry: PluginRegistry
    store: PluginStore

    @property
    def suffix(self) -> str:
        return self.entry.contribution.options["suffix"]

    @property
    def file_filter(self) -> str:
        title = " ".join(re.sub(r"[;()*?\[\]]", " ", self.entry.contribution.label).split())[:80]
        return f"{title or 'Spectra'} — plugin (*{self.suffix})"

    def require_active(self) -> None:
        require_active_contribution(self.entry, self.registry, self.store)

    def _invoke(self, request: ImportRequest | ExportRequest) -> ImportResult | ExportArtifact:
        checkpoint()
        self.require_active()
        try:
            result = self.entry.contribution.implementation(request, _Context())
        except JobCancelled:
            raise
        except (Exception, SystemExit) as exc:
            raise ValueError(f"{self.entry.contribution.label} could not handle the selected data: {exc}") from exc
        checkpoint()
        self.require_active()
        return result

    def read(self, path: Path) -> ParsedMeasurements:
        if self.entry.contribution.slot != IMPORTER_SLOT or path.suffix.casefold() != self.suffix:
            raise ValueError(f"Choose a {self.suffix} file for this importer.")
        self.require_active()
        if not path.is_file():
            raise ValueError("Choose a regular file for this importer.")
        with path.open("rb") as handle:
            content = handle.read(_MAX_FILE_BYTES + 1)
        if len(content) > _MAX_FILE_BYTES:
            raise ValueError("The selected file exceeds the plugin import size limit.")
        result = self._invoke(ImportRequest(content, filename_hint=path.name))
        if not isinstance(result, ImportResult) or len(result.spectra) > _MAX_SPECTRA:
            raise ValueError("The importer returned an invalid spectrum batch.")
        measurements = []
        point_count = 0
        for item in result.spectra:
            checkpoint()
            if not isinstance(item, ImportedSpectrum) or not isinstance(item.spectrum, SpectrumView):
                raise ValueError("The importer returned an invalid spectrum.")
            view = item.spectrum
            point_count += len(view.x)
            if point_count > _MAX_POINTS:
                raise ValueError("The imported spectra exceed the total point limit.")
            metadata = _import_metadata(item.metadata)
            name = _text(item.name) if item.name is not None else dict(metadata).get("sample_name", path.stem)
            trace = ObservedSpectrum(
                list(view.x), list(view.y), kind=SignalKind.RAMAN, name=name or path.stem,
                source_path=str(path), x_unit=_text(view.x_unit, 80), y_unit=_text(view.y_unit, 80),
            )
            measurements.append(ParsedMeasurement(trace, metadata))
        return ParsedMeasurements(tuple(measurements), _warnings(result.warnings))

    def write(self, path: Path, snapshot: ExportSnapshot, *, overwrite: bool = False) -> tuple[str, ...]:
        if self.entry.contribution.slot != EXPORT_FORMAT_SLOT or path.suffix.casefold() != self.suffix:
            raise ValueError(f"Choose a {self.suffix} destination for this exporter.")
        result = self._invoke(ExportRequest(snapshot))
        if (not isinstance(result, ExportArtifact) or not isinstance(result.content, bytes)
                or len(result.content) > _MAX_FILE_BYTES or not _text(result.media_type, 120)):
            raise ValueError("The exporter returned an invalid artifact.")
        warnings = _warnings(result.warnings)
        # The plugin's filename hint cannot change the user-selected destination.
        with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
        try:
            temporary.write_bytes(result.content)
            checkpoint()
            self.require_active()
            if overwrite:
                temporary.replace(path)
            else:
                os.link(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        return warnings


def list_data_formats(
    slot: str, *, registry: PluginRegistry | None = None, store: PluginStore | None = None,
) -> tuple[PluginDataFormat, ...]:
    if slot not in (IMPORTER_SLOT, EXPORT_FORMAT_SLOT):
        raise ValueError("Not a spectrum data format slot.")
    registry = get_registry() if registry is None else registry
    entries = registry.contributions(slot)
    if not entries:
        return ()
    store = PluginStore(app_data_root() / "plugins") if store is None else store
    enabled = enabled_plugin_ids(store)
    return tuple(PluginDataFormat(entry, registry, store) for entry in entries
                 if approved_contribution(entry, store, enabled))
