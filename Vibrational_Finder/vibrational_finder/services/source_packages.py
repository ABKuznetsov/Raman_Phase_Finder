"""A cached spectroscopy data package."""

from contextlib import contextmanager
from contextvars import ContextVar
from time import monotonic
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

from vibrational_finder.cancellation import checkpoint


progress = ContextVar("library_progress", default=None)


def same_archive(path, other):
    if not other.is_file() or path.stat().st_size != other.stat().st_size:
        return False
    with path.open("rb") as left, other.open("rb") as right:
        while True:
            checkpoint()
            data = left.read(1024 * 1024)
            if data != right.read(len(data)):
                return False
            if not data:
                return True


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
            report = progress.get()
            last = 0.
            while True:
                checkpoint()
                data = response.read(256 * 1024)
                if not data:
                    break
                output.write(data)
                if report and monotonic() - last > .25:
                    last = monotonic()
                    report("transfer", output.tell(), 0)
        if report:
            report("verify", 0, 0)
        yield temporary
        checkpoint()
        temporary.replace(target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
