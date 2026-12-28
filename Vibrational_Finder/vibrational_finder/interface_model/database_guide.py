"""First-run reference setup shared by desktop frontends. Opening it never starts a download."""
from __future__ import annotations

from dataclasses import dataclass
import json

from vibrational_finder.apps.distribution import offline
from vibrational_finder.cancellation import JobCancelled, checkpoint
from vibrational_finder.component_store import atomic
from vibrational_finder.core.app_paths import app_data_root
from .language import tr
from .learning import demo_mode


@dataclass(frozen=True)
class Download:
    name: str
    label: str
    package: str | None = None

    @property
    def source_id(self):
        return self.name.lower()


SOURCES = (
    Download("RRUFF", "RRUFF · Mineral spectra, excellent quality, unoriented", "excellent_unoriented"),
    Download("ROD", "ROD · Experimental and calculated Raman spectra"),
)
TITLE = "Databases and search"
HEADING = "Download reference spectra"
INTRO = "Select one or both databases. They will download one at a time. You can search the saved spectra offline."
SEARCH = (
    ("Find a reference", "On the Elements tab, choose a database, enter a name or formula such as SiO2 and click Search database. Select a row to preview the spectrum."),
    ("Identify a sample", "In Manage databases, check the sources to use. Import your spectrum and click Identify compounds. Select a candidate to compare the curves. Click ? for a breakdown of the score."),
)
HIDE = "Do not show again"
LATER = "Not now"
MANAGE = "Manage databases…"
GET = "Download"
NO_NETWORK = "Downloads are disabled in offline mode. You can connect a local library in Manage databases."
SAVE_ERROR = "Could not save the startup preference."
UNAVAILABLE = "This download is unavailable. Check the database status and try again."
OPERATION = "download_collections"
DOWNLOADING = "Downloading {name}…"
DONE = "Downloaded"
FAILED = "Could not download {name}. Try again later."


def selected_sources(ids):
    ids = set(ids)
    return tuple(item for item in SOURCES if item.source_id in ids)


def rruff_url(package):
    from vibrational_finder.services.rruff_source import RRUFF_RAMAN_ARCHIVES
    return RRUFF_RAMAN_ARCHIVES[package]


@dataclass(frozen=True)
class RruffGuide:
    """Keep the original archive selection while the user visits the browser."""
    package: str

    @property
    def url(self):
        return rruff_url(self.package)

    def instructions(self):
        return tr("1. Save {file} in your browser. Do not unzip it.\n"
                  "2. Return here, click Install from ZIP… and select the downloaded file.").format(
                      file=self.url.rsplit("/", 1)[-1])

    def open_browser(self, launch):
        if not downloads_enabled():
            return tr(NO_NETWORK)
        try:
            if launch(self.url):
                return ""
        except OSError:
            pass
        return tr("Could not open the browser. Copy the link below and open it manually.")


def archive_url(name, package):
    if name == "RRUFF":
        return rruff_url(package)
    if name == "OpenSpecy":
        from vibrational_finder.plugins.bundled.raman_libraries.openspecy_source import OpenSpecyLibrarySource
        return OpenSpecyLibrarySource.url
    if name == "Oulu CRD":
        from vibrational_finder.plugins.bundled.raman_libraries.oulu_source import OULU_ARCHIVE_URL
        return OULU_ARCHIVE_URL
    raise ValueError("No direct download.")


EXTRA = ("OpenSpecy", "Oulu CRD", "WURM")


def retry_message(name):
    if name == "RRUFF":
        return tr("RRUFF download failed. In Manage databases, choose RRUFF, download in browser and install the ZIP without unpacking it.")
    if name == "ROD":
        return tr("The ROD database is unavailable. Try again later.")
    if name in EXTRA:
        return tr("{name} is unavailable. Try again later or install a saved library file.").format(name=name)
    return tr(FAILED).format(name=name)


def download_parameters(choices):
    return {"operation": OPERATION, **{item.source_id: True for item in choices}}


def requested_sources(parameters):
    """Accept only explicit selections from the built-in guide, never URLs or package paths."""
    choices = selected_sources(parameters)
    if (not choices or parameters.keys() != download_parameters(choices).keys()
            or parameters.get("operation") != OPERATION
            or not all(parameters[item.source_id] is True for item in choices)):
        raise ValueError("Select at least one reference database.")
    return choices


INDEX_FAILED = "Database saved. Indexing is incomplete. Check the scientific libraries and click Build index to resume."
INDEXING = "Preparing for Match and Gain"
MANUAL = "RRUFF could not be downloaded automatically."


def download_warning(message):
    warnings = []
    if manual_download_needed(message):
        warnings.append(tr(MANUAL))
    if retry_message("ROD") in message:
        warnings.append(retry_message("ROD") + " " + tr("If you have a ZIP archive, choose Install from ZIP… under ROD."))
    warnings.extend(retry_message(name) for name in EXTRA if retry_message(name) in message)
    if tr(INDEX_FAILED) in message:
        warnings.append(tr(INDEX_FAILED))
    return "\n\n".join(warnings)


def manual_download_needed(message):
    return retry_message("RRUFF") in message


def maintain(settings, name, operation, package, notify):
    """Run transfer and incremental preparation in the same cancellable job."""
    from vibrational_finder.services.source_packages import progress
    from vibrational_finder.services.source_management import PreparedLibrary

    if name not in ("RRUFF", "ROD", *EXTRA) or operation not in ("update", "install_zip", "install_rds", "build_index"):
        return settings.operate(name, operation, package)

    def report(stage, done, total):
        if stage == "transfer":
            label = tr("Reading RDS" if operation == "install_rds" else "Reading ZIP" if operation == "install_zip" else "Downloading")
            detail = f"{label} · {done / 1048576:.1f} {tr('MiB')}"
        elif stage == "records":
            detail = tr("Downloading") + f" · {done} / {total}"
        elif stage == "verify":
            detail = tr("Checking archive")
        else:
            detail = tr(INDEXING) + (f" · {done} / {total}" if total else "…")
        notify(f"{name} · {detail}")

    token = progress.set(report)
    try:
        if operation == "build_index":
            return settings.operate(name, operation, package)
        transferred = settings.operate(name, operation, package)
        checkpoint()
        if isinstance(transferred, PreparedLibrary):
            return transferred
        if name == "WURM":
            return PreparedLibrary(tr("Index up to date"))
        report("index", 0, 0)
        try:
            indexed, skipped = settings.operate(name, "build_index")
        except JobCancelled:
            raise
        except Exception:
            return PreparedLibrary(tr(INDEX_FAILED))
        return PreparedLibrary(tr("Indexed {indexed}, skipped {skipped}").format(indexed=indexed, skipped=skipped)
                               if indexed or skipped else tr("Index up to date"))
    finally:
        progress.reset(token)


def download_collections(settings, choices, progress):
    """One cancellable job. A failed source must not prevent other requested updates."""
    if not downloads_enabled():
        raise ValueError(tr(NO_NETWORK))
    results = []
    succeeded = False
    for index, item in enumerate(choices, 1):
        checkpoint()
        progress(tr(DOWNLOADING).format(name=f"{item.name} ({index}/{len(choices)})"))
        try:
            report = maintain(settings, item.name, "update", item.package, progress)
        except JobCancelled:
            raise
        except Exception:
            results.append(retry_message(item.name))
        else:
            succeeded = True
            results.append(f"{item.name} · {tr(DONE)} · {report.detail}")
        checkpoint()
    summary = "\n".join(results)
    if not succeeded:
        raise RuntimeError(summary)
    return summary


def _path():
    return app_data_root() / "settings" / "database-guide.json"


def hidden():
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
        return isinstance(data, dict) and data.get("hidden") is True
    except (OSError, ValueError, RecursionError):
        return False


def remember(value):
    if hidden() != value:
        atomic(_path(), json.dumps({"hidden": bool(value)}).encode())


def should_offer(sources=None):
    if demo_mode() or hidden():
        return False
    if sources is None:
        from vibrational_finder.services.local_reference_catalog import LocalReferenceCatalog
        sources = LocalReferenceCatalog().sources()
    builtins = {item.source_id for item in SOURCES}
    return not any(source.id in builtins
                   and source.status == "ready" and source.count != 0 for source in sources)


def downloads_enabled():
    return not demo_mode() and not offline()
