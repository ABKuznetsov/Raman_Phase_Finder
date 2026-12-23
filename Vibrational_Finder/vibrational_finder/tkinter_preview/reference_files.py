"""Reference dialog flow driven only by the public Raman frontend host."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from vibrational_finder.interface_model.language import tr
from vibrational_finder.plugin_api.data import ReferenceSearchRequest
from vibrational_finder.plugin_api.frontend import EXPORT_ACCEPTED_REFERENCES, FrontendCommand

if TYPE_CHECKING:
    from vibrational_finder.plugin_api.common import ArtifactRef
    from vibrational_finder.plugin_api.data import ReferenceCandidate, ReferenceKey
    from vibrational_finder.plugin_api.frontend import FrontendHost, FrontendView


# An older host can still run the preview; it simply does not offer these actions.
LIST_FORMATS = "raman.references.formats"
IMPORT_REFERENCE = "raman.references.import"
SEARCH_REFERENCES = "raman.references.search"
EXPORT_REFERENCE = "raman.references.export"
FileTypes = tuple[tuple[str, str], ...]


def export_filename(path: str, filetypes: FileTypes, chosen_label: str) -> str:
    if not path or Path(path).suffix:
        return path
    return path + dict(filetypes).get(chosen_label, "*.rref").removeprefix("*")


def _formats(view: FrontendView, *, exporting: bool = False) -> FileTypes:
    return tuple(
        (f"{tr(item.label)} (*{item.suffix})", f"*{item.suffix}")
        for item in view.reference_formats
        if (item.can_export if exporting else item.can_import)
    )


class ReferenceFileActions:
    """Wait for each host job without blocking Tk, then open its next dialog."""

    def __init__(
        self, host: FrontendHost, *, defer: Callable[[Callable[[], None]], object],
        status: Callable[[str], None], choose_import: Callable[[FileTypes], str],
        query_library: Callable[[], str | None],
        choose_card: Callable[[tuple[ReferenceCandidate, ...], bool], ReferenceKey | None],
        choose_export: Callable[[ReferenceCandidate, FileTypes], str],
    ) -> None:
        self.host = host
        self.defer = defer
        self.status = status
        self.choose_import = choose_import
        self.query_library = query_library
        self.choose_card = choose_card
        self.choose_export = choose_export
        self._waiting: tuple[ArtifactRef, int, Callable[[FrontendView], None]] | None = None
        self._dialog_pending = False

    def import_card(self, view: FrontendView | None) -> None:
        if view is not None and not self._dialog_pending and self._waiting is None:
            self._submit(view, LIST_FORMATS, then=self._import_with_formats)

    def export_card(self, view: FrontendView | None) -> None:
        if view is not None and not self._dialog_pending and self._waiting is None:
            self._submit(view, LIST_FORMATS, then=self._search_library)

    def export_accepted(self, view: FrontendView, targets, choose) -> None:
        if self._dialog_pending or self._waiting is not None:
            return

        def export(current):
            selection = choose(current, targets)
            if selection is not None:
                suffix, path, overwrite = selection
                self._submit(current, EXPORT_ACCEPTED_REFERENCES, targets=targets, selected_paths=(path,),
                             parameters={"suffix": suffix, "overwrite": overwrite})

        self._submit(view, LIST_FORMATS, then=export)

    def observe(self, view: FrontendView) -> None:
        if self._waiting is None:
            return
        target, submitted_revision, callback = self._waiting
        if view.revision <= submitted_revision:
            return
        job = next((job for job in view.jobs if job.target == target), None)
        if job is not None and job.status in {"queued", "running"}:
            return
        self._waiting = None
        if job is None:
            self.status(tr("The reference request was superseded. Open the dialog again."))
        elif job.status == "finished":
            self._dialog_pending = True
            self.defer(lambda: self._run_dialog(view, callback))

    def _run_dialog(self, view: FrontendView, callback: Callable[[FrontendView], None]) -> None:
        try:
            if self.host.read_view(view.revision) is not None:
                self.status(tr("The reference view changed. Open the dialog again."))
            else:
                callback(view)
        finally:
            self._dialog_pending = False

    def _submit(
        self, view: FrontendView, action: str, *, then: Callable[[FrontendView], None] | None = None, **fields,
    ) -> None:
        if not any(item.id == action for item in view.actions):
            self.status(tr("This reference action is not currently available."))
            return
        receipt = self.host.submit(FrontendCommand(action, view.revision, **fields))
        if receipt.message:
            self.status(tr(receipt.message))
        if then is not None and receipt.status == "accepted" and receipt.job is not None:
            self._waiting = receipt.job, view.revision, then

    def _import_with_formats(self, view: FrontendView) -> None:
        if path := self.choose_import(_formats(view)):
            self._submit(view, IMPORT_REFERENCE, selected_paths=(path,))

    def _search_library(self, view: FrontendView) -> None:
        text = self.query_library()
        if text is not None:
            self._submit(
                view, SEARCH_REFERENCES, then=self._export_from_results,
                reference_source_id="user", reference_query=ReferenceSearchRequest(text=text, limit=100),
            )

    def _export_from_results(self, view: FrontendView) -> None:
        results = view.reference_search
        if results is None or not results.candidates:
            self.status(tr("No matching cards in the User Library."))
            return
        key = self.choose_card(results.candidates, results.next_cursor is not None)
        if key is None:
            return
        card = next((item for item in results.candidates if item.key == key), None)
        if card is None or self.host.read_view(view.revision) is not None:
            self.status(tr("The reference selection changed. Open the dialog again."))
            return
        if path := self.choose_export(card, _formats(view, exporting=True)):
            self._submit(view, EXPORT_REFERENCE, reference_export_key=card.key, selected_paths=(path,))
