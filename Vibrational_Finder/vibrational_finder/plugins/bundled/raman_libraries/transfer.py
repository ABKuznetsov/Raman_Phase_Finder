"""The same format checks protect local imports and website updates."""
from pathlib import Path
import ssl
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen
from urllib.error import URLError

import certifi

from vibrational_finder.cancellation import checkpoint
from vibrational_finder.services.source_packages import staged_download, same_archive


class ArchiveTransfer:
    def _package(self, key):
        package, = self.available_libraries()
        if key not in (package.key, None):
            raise ValueError("Unknown library package.")
        return package

    def download_library(self, key=None):
        package = self._package(key)
        context = ssl.create_default_context()
        context.load_verify_locations(cafile=certifi.where())
        request = Request(package.url, headers={"User-Agent": "Raman-Phase-Finder"})
        for attempt in range(2):
            checkpoint()
            try:
                with urlopen(request, timeout=90, context=context) as stream:
                    return self._install(package, stream)
            except (URLError, TimeoutError, ssl.SSLError):
                if attempt:
                    raise

    def install_archive(self, key, path):
        package = self._package(key)
        if Path(path).suffix.lower() != package.path.suffix:
            raise ValueError("Unexpected library file type.")
        with Path(path).open("rb") as stream:
            return self._install(package, stream)

    def _install(self, package, stream):
        self.cache_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=self.cache_root) as folder:
            staged = Path(folder) / package.path.name
            with staged_download(staged, stream) as partial:
                if partial.stat().st_size > 256 * 1024**2:
                    raise ValueError("Library file is too large.")
            if (same_archive(staged, package.path) and self.index_path.is_file()
                    and self.index_path.stat().st_mtime_ns >= package.path.stat().st_mtime_ns
                    and self.indexed_band_count()):
                from vibrational_finder.services.source_management import PreparedLibrary
                from vibrational_finder.interface_model.language import tr
                return PreparedLibrary(tr("Index up to date"))
            self._validate_download(staged)
            checkpoint()
            staged.replace(package.path)
        return package.path
