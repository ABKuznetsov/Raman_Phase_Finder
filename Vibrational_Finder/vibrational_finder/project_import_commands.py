"""Batch measurement import without a frontend or an eager parser dependency."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from vibrational_finder.cancellation import JobCancelled, checkpoint
from vibrational_finder.core.task_runtime import run_core_task
from vibrational_finder.io.scientific_folder_import import collect_scientific_folder_groups, unique_series_name
from vibrational_finder.models import ObservedSpectrum
from vibrational_finder.project_document import ProjectDocument
from vibrational_finder.project_model import append_observed_spectrum, normalize_project_state
from vibrational_finder.project_series import ProjectSeries, assign_spectrum_to_series


@dataclass(frozen=True, slots=True)
class ProjectImportResult:
    imported_ids: tuple[str, ...]
    failures: tuple[str, ...]
    first_directory: Path | None
    warnings: tuple[str, ...] = ()


def import_status(result: ProjectImportResult) -> str:
    from vibrational_finder.interface_model.language import tr

    count = len(result.imported_ids)
    summary = tr("Imported {n} spectrum" if count == 1 else "Imported {n} spectrums").format(n=count)
    if result.failures:
        summary += f" · {tr('{n} failed').format(n=len(result.failures))} · {result.failures[0]}"
    elif result.warnings:
        summary += f" · {result.warnings[0]}"
    return summary


@dataclass(frozen=True, slots=True)
class ParsedMeasurement:
    spectrum: ObservedSpectrum
    metadata: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class ParsedMeasurements:
    """Multiple measurements from one selected file, with detached metadata."""

    measurements: tuple[ParsedMeasurement, ...]
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _ParsedSpectrum:
    path: Path
    spectrum: ObservedSpectrum
    metadata: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class _PreparedBatch:
    directory: Path
    entries: tuple[_ParsedSpectrum | str, ...]
    series_name: str | None = None


@dataclass(frozen=True, slots=True)
class PreparedProjectImport:
    """Parsed measurements and failures in input order, detached from the project."""

    batches: tuple[_PreparedBatch, ...]
    warnings: tuple[str, ...] = ()


def _read_spectrum(path: Path) -> object:
    from vibrational_finder.io.xy_loader import load_raman_spectrum

    warnings: list[str] = []
    spectrum = load_raman_spectrum(path, on_warning=warnings.append)
    if warnings and isinstance(spectrum, ObservedSpectrum):
        return ParsedMeasurements((ParsedMeasurement(spectrum),), tuple(warnings))
    return spectrum


def _supported_extensions() -> Iterable[str]:
    from vibrational_finder.io.xy_loader import supported_spectrum_extensions

    return supported_spectrum_extensions()


def prepare_project_import(
    paths: Sequence[str | Path],
    *,
    parser: Callable[[Path], object] = _read_spectrum,
    supported_extensions: Callable[[], Iterable[str]] = _supported_extensions,
) -> PreparedProjectImport:
    """Walk folders and parse measurements without accessing the live project."""
    def prepare() -> PreparedProjectImport:
        return _prepare_project_import(paths, parser=parser, supported_extensions=supported_extensions)

    # The stock reader uses Core on the caller's thread. Explicit importers
    # retain their existing execution path and permission checks.
    return run_core_task(prepare) if parser is _read_spectrum else prepare()


def _prepare_project_import(
    paths: Sequence[str | Path],
    *,
    parser: Callable[[Path], object],
    supported_extensions: Callable[[], Iterable[str]],
) -> PreparedProjectImport:
    warnings: list[str] = []

    def parse(path: Path) -> tuple[_ParsedSpectrum | str, ...]:
        checkpoint()
        try:
            spectrum = parser(path)
        except JobCancelled:
            raise
        except Exception as exc:
            checkpoint()
            return (f"{path}: {exc}",)
        checkpoint()
        if isinstance(spectrum, ParsedMeasurements):
            warnings.extend(f"{path.name}: {warning}" for warning in spectrum.warnings)
            return tuple(_ParsedSpectrum(path, item.spectrum, item.metadata) for item in spectrum.measurements)
        if not isinstance(spectrum, ObservedSpectrum):
            return (f"{path}: not an observed spectrum",)
        return (_ParsedSpectrum(path, spectrum),)

    batches: list[_PreparedBatch] = []
    for raw_path in paths:
        checkpoint()
        path = Path(raw_path)
        try:
            is_folder = path.is_dir()
            groups = collect_scientific_folder_groups(path, supported_extensions()) if is_folder else []
        except OSError as exc:
            batches.append(_PreparedBatch(path.parent, (f"{path}: {exc}",)))
            continue
        if not is_folder:
            batches.append(_PreparedBatch(path.parent, parse(path)))
        elif not groups:
            batches.append(_PreparedBatch(path, (f"{path}: no supported Raman spectra",)))
        else:
            for group in groups:
                entries = tuple(entry for member in group.paths for entry in parse(member))
                batches.append(_PreparedBatch(path, entries, group.name))
    checkpoint()
    return PreparedProjectImport(tuple(batches), tuple(warnings))


def apply_project_import(document: ProjectDocument, prepared: PreparedProjectImport, *,
                         metadata: dict[str, str] | None = None) -> ProjectImportResult:
    """Apply the readable measurements against the current project as one edit."""
    project = document.state
    imported: list[str] = []
    failures: list[str] = []
    first_directory = None
    existing_names = [series.name for series in project.series]
    for batch in prepared.batches:
        series = None
        if batch.series_name is not None:
            series = ProjectSeries.create(unique_series_name(batch.series_name, existing_names))
            project.series.append(series)
        for entry in batch.entries:
            if isinstance(entry, str):
                failures.append(entry)
                continue
            spectrum = entry.spectrum
            try:
                append_observed_spectrum(project, spectrum)
            except ValueError as exc:
                failures.append(f"{entry.path}: {exc}")
                continue
            imported.append(spectrum.id)
            if entry.metadata or metadata:
                project.sample_metadata[spectrum.id] = {**dict(entry.metadata), **(metadata or {})}
            if first_directory is None:
                first_directory = batch.directory
            if series is not None:
                assign_spectrum_to_series(project.series, spectrum.id, series.id)
        if series is not None:
            if series.spectrum_ids:
                existing_names.append(series.name)
            else:
                project.series.remove(series)

    if imported:
        normalize_project_state(project)
        if project.active_spectrum_key is None:
            project.active_spectrum_key = imported[0]
        document.sync_spectrum_index()
        document.mark_changed()
    return ProjectImportResult(tuple(imported), tuple(failures), first_directory, prepared.warnings)


def import_project_spectra(
    document: ProjectDocument,
    paths: Sequence[str | Path],
    *,
    parser: Callable[[Path], object] = _read_spectrum,
    supported_extensions: Callable[[], Iterable[str]] = _supported_extensions,
) -> ProjectImportResult:
    """Synchronously keep the readable measurements as one project edit."""
    prepared = prepare_project_import(paths, parser=parser, supported_extensions=supported_extensions)
    return apply_project_import(document, prepared)
