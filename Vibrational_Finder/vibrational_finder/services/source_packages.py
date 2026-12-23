"""A cached spectroscopy data package."""

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

from vibrational_finder.cancellation import checkpoint


@dataclass(frozen=True, slots=True)
class ResearchPackage:
    key: str
    label: str
    url: str
    path: Path

    @property
    def is_cached(self) -> bool:
        return self.path.is_file()


@contextmanager
def staged_download(target, response):
    """Preserve the current cache until the download and format checks finish."""
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(dir=target.parent, suffix=".part", delete=False) as output:
            temporary = Path(output.name)
            while True:
                checkpoint()
                data = response.read(256 * 1024)
                if not data:
                    break
                output.write(data)
        yield temporary
        checkpoint()
        temporary.replace(target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
