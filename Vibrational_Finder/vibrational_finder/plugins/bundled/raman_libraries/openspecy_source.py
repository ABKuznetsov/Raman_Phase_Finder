"""OpenSpecy medoids, restricted to explicitly labelled Raman profiles."""
from pathlib import Path
import warnings

import numpy as np

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.services.research_raman_source import ResearchRamanSource
from vibrational_finder.services.source_packages import progress
from .transfer import ArchiveTransfer


class OpenSpecyLibrarySource(ArchiveTransfer, ResearchRamanSource):
    name = "OpenSpecy"
    package_key = "medoid_nobaseline"
    package_label = "OpenSpecy · baseline-corrected medoids"
    filename = "medoid_nobaseline.rds"
    url = "https://osf.io/download/8f3sg/"
    license_notice = "OpenSpecy · OSF 8f3sg"
    band_recipe_version = "openspecy-raman-v1"

    def _read(self, path: Path):
        try:
            import rdata
        except ImportError as exc:
            raise RuntimeError("OpenSpecy requires rdata. Install additional import formats.") from exc
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", category=UserWarning, module=r"rdata\.conversion\._conversion")
            result = rdata.conversion.convert(rdata.parser.parse_file(path))
        if not isinstance(result, dict) or not {"metadata", "spectra", "wavenumber"} <= result.keys():
            raise ValueError("Invalid OpenSpecy RDS.")
        return result

    def _validate_download(self, path):
        if not any(np.isfinite(y).sum() >= 7 for _, _, y in self._spectra(path)):
            raise ValueError("No Raman spectra in the OpenSpecy file.")

    def _spectra(self, path):
        data = self._read(path)
        axis = np.asarray(data["wavenumber"], dtype=float).reshape(-1)
        order = np.argsort(axis)
        x = axis[order]
        if len(x) < 3 or not np.isfinite(x).all() or np.any(np.diff(x) <= 0):
            raise ValueError("Invalid OpenSpecy axis.")
        x = x.tolist()
        frame, profiles = data["metadata"], data["spectra"]
        frame = frame[frame["spectrum_type"].str.strip().str.lower() == "raman"].fillna(
            {key: "" for key in ("spectrum_identity", "sample_name", "ideal_chemistry",
                                 "material_class", "organization", "citation", "url") if key in frame})
        report = progress.get()
        for i, (_, row) in enumerate(frame.iterrows(), 1):
            checkpoint()
            if report and (i % 40 == 0 or i == len(frame)):
                report("index", i, len(frame))
            key = str(row["sample_name"])
            if not key or key not in profiles:
                continue
            values = np.asarray(profiles[key], dtype=float)
            if values.shape != (len(x),):
                continue
            record = self._record(key, str(row["spectrum_identity"]) or key, str(row.get("ideal_chemistry", "")),
                                  material_class=str(row.get("material_class", "")),
                                  organization=str(row.get("organization", "")),
                                  citation=str(row.get("citation", "")), url=str(row.get("url", "")))
            yield record, x, values[order]
