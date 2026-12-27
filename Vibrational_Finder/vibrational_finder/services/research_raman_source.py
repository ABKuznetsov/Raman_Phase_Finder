from __future__ import annotations

from collections.abc import Iterator
from contextlib import closing
import math
from pathlib import Path
import shutil
import sqlite3
import ssl
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.request import urlopen

import certifi
import numpy as np

from vibrational_finder.core.cache import app_cache_dir
from vibrational_finder.core.data_sources import SourceQuery
from vibrational_finder.core.models import CandidateRecord, SignalKind
from vibrational_finder.services.library_index import _extractor
from vibrational_finder.cancellation import checkpoint
from vibrational_finder.models import ReferenceSpectrum

from vibrational_finder.services.reference_cache import ReferenceSpectrumCache


from vibrational_finder.services.source_packages import ResearchPackage as ResearchPackage

def research_axis(columns: list[str]) -> tuple[list[int], list[float]]:
    values: list[tuple[float, int]] = []
    for i, column in enumerate(columns):
        try:
            value = float(column)
        except ValueError:
            continue
        if math.isfinite(value):
            values.append((value, i))
    values.sort()
    x = [value for value, _ in values]
    if len(x) < 3 or len(set(x)) != len(x):
        raise ValueError("The file must contain distinct numeric Raman-shift columns.")
    return [i for _, i in values], x


class ResearchRamanSource:
    name: str
    package_key: str
    package_label: str
    url: str
    filename: str
    license_notice: str
    band_recipe_version = "research-scipy-max-v1"

    def __init__(self, cache_root: str | Path | None = None) -> None:
        self.cache_root = Path(cache_root) if cache_root is not None else app_cache_dir() / self.name.lower()
        self.index_path = self.cache_root / "reference_index.sqlite"
        self.reference_cache: ReferenceSpectrumCache | None = None
        self.refresh_index()

    def available_libraries(self) -> list[ResearchPackage]:
        return [ResearchPackage(self.package_key, self.package_label, self.url, self.cache_root / self.filename)]

    def download_library(self, key: str | None = None) -> Path:
        package = self.available_libraries()[0]
        if key is not None and key != package.key:
            raise ValueError(f"Unknown {self.name} package: {key}")
        self.cache_root.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=self.cache_root, suffix=".part", delete=False) as handle:
            partial = Path(handle.name)
        try:
            context = ssl.create_default_context(cafile=certifi.where())
            with urlopen(package.url, timeout=120, context=context) as response, partial.open("wb") as handle:
                shutil.copyfileobj(response, handle, length=1024 * 1024)
                size = getattr(response, "headers", {}).get("Content-Length")
                if size is not None and handle.tell() != int(size):
                    raise OSError("Incomplete dataset download.")
            self._validate_download(partial)
            partial.replace(package.path)
        finally:
            partial.unlink(missing_ok=True)
        # Rebuilding the index is a separate, explicit operation.
        self.index_path.unlink(missing_ok=True)
        self.refresh_index()
        return package.path

    def refresh_index(self) -> None:
        self.reference_cache = ReferenceSpectrumCache(self.cache_root) if self.index_path.is_file() else None

    def clear(self) -> None:
        self.available_libraries()[0].path.unlink(missing_ok=True)
        self.index_path.unlink(missing_ok=True)
        self.refresh_index()

    def indexed_count(self) -> int:
        if self.reference_cache is None:
            return 0
        with closing(sqlite3.connect(self.index_path)) as db:
            return int(db.execute("select count(*) from research_profiles").fetchone()[0])

    def indexed_band_count(self) -> int:
        cache = self.reference_cache
        return cache.indexed_band_reference_count(self.name, self.band_recipe_version) if cache else 0

    def clear_band_index(self) -> None:
        if self.reference_cache is not None:
            self.reference_cache.clear_band_index(self.name)

    def status_row(self) -> list[str]:
        package = self.available_libraries()[0]
        count = self.indexed_count()
        if count:
            state, text = "Indexed", f"{self.indexed_band_count():,} line-indexed references"
        elif package.is_cached:
            state, text = "Downloaded", "Use Build line index to make references searchable"
        else:
            state, text = "External", "Not downloaded; use Download / update"
        return [self.name, state, f"{text} • {self.license_notice}", str(count), "", str(self.cache_root)]

    def search(self, query: SourceQuery, *, limit=-1) -> list[CandidateRecord]:
        return self.reference_cache.search(query, sources=[self.name], limit=limit) if self.reference_cache else []

    def load_spectrum(self, candidate: CandidateRecord) -> ReferenceSpectrum:
        cache = self.reference_cache
        if cache is None:
            raise FileNotFoundError(f"{self.name} is not indexed")
        with closing(sqlite3.connect(self.index_path)) as db:
            row = db.execute(
                "select axis.data, profiles.data from research_axis axis cross join research_profiles profiles "
                "where profiles.key = ?", (candidate.key,),
            ).fetchone()
        if row is None:
            raise KeyError(candidate.key)
        x = np.frombuffer(row[0], dtype="<f8")
        y = np.frombuffer(row[1], dtype="<f4")
        valid = np.isfinite(y)
        return ReferenceSpectrum(
            x=x[valid].tolist(), y=y[valid].tolist(),
            kind=SignalKind.RAMAN, name=candidate.name, record=candidate,
            band_set=cache.load_band_set(candidate.key, self.band_recipe_version),
        )

    def build_band_index(self) -> tuple[int, int]:
        package = self.available_libraries()[0]
        if not package.is_cached:
            raise FileNotFoundError(f"Download {self.name} first using Download / update.")
        indexed = skipped = 0
        with TemporaryDirectory(dir=self.cache_root, prefix="index-") as staging:
            cache = ReferenceSpectrumCache(staging)
            with closing(sqlite3.connect(cache.index_path)) as db, db:
                db.execute("create table research_axis (data blob not null)")
                db.execute("create table research_profiles (key text primary key, data blob not null)")
            points: list[float] | None = None
            records = []
            profiles = []
            band_sets = []

            def flush() -> None:
                cache.upsert_records(records)
                cache.upsert_band_sets(band_sets, self.band_recipe_version)
                with closing(sqlite3.connect(cache.index_path)) as db, db:
                    db.executemany("insert into research_profiles values (?, ?)", profiles)
                records.clear()
                profiles.clear()
                band_sets.clear()

            extract = _extractor(self.name)
            for record, x, y in self._spectra(package.path):
                checkpoint()
                values = np.where(np.isfinite(y), y, np.nan).astype("<f4")
                valid = np.isfinite(values)
                if values.shape != (len(x),) or valid.sum() < 7 or np.ptp(values[valid]) <= 0:
                    skipped += 1
                    continue
                if points is None:
                    points = x
                    with closing(sqlite3.connect(cache.index_path)) as db, db:
                        db.execute("insert into research_axis values (?)", (np.asarray(x, dtype="<f8").tobytes(),))
                reference = ReferenceSpectrum(x=np.asarray(x)[valid].tolist(), y=values[valid].tolist(),
                                              kind=SignalKind.RAMAN, record=record)
                result = extract(reference)
                records.append(record)
                profiles.append((record.key, values.tobytes()))
                if result:
                    band_sets.append(result)
                    indexed += 1
                else:
                    skipped += 1
                if len(records) >= 128:
                    flush()
            if records:
                flush()
            checkpoint()
            if not indexed:
                raise ValueError(f"{self.name} contains no usable single-component Raman references.")
            cache.index_path.replace(self.index_path)
        self.refresh_index()
        return indexed, skipped

    def _record(self, identifier: str, name: str, formula: str = "", **metadata: str) -> CandidateRecord:
        return CandidateRecord(
            key=f"{self.name}:{identifier}", source=self.name, entry_id=identifier, name=name,
            formula=formula, kind=SignalKind.RAMAN,
            metadata={"origin": "experimental", "dataset": self.package_key, **metadata},
        )

    def _validate_download(self, path: Path) -> None:
        raise NotImplementedError

    def _spectra(self, path: Path) -> Iterator[tuple[CandidateRecord, list[float], list[float]]]:
        raise NotImplementedError
