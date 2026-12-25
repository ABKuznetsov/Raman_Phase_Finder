"""User Library entry point for Tk. Storage and revisions belong to the host."""

from dataclasses import replace
import json
import tkinter as tk
from tkinter import ttk

from vibrational_finder.interface_model.language import tr
from vibrational_finder.interface_model.reference_authoring import ReferenceCardDraft
from vibrational_finder.plugin_api.data import ReferenceEditTarget, ReferenceSearchRequest
from vibrational_finder.plugin_api.frontend import (
    CREATE_REFERENCE, FrontendCommand, OPEN_REFERENCE_EDIT, SEARCH_REFERENCES, UPDATE_REFERENCE,
)

from .reference_editor import ReferenceCardEditor


class ReferenceLibraryWindow(tk.Toplevel):
    def __init__(self, desktop, *, create=False, payload=None):
        super().__init__(desktop.root)
        self.host = desktop.host
        self.editor = None
        self._cards = {}
        self._waiting = False
        self._next_cursor = None
        self._query = None
        self.title(tr("Raman User Library"))
        self.geometry("670x410")
        self.minsize(470, 300)
        self.transient(desktop.root)
        self.bind("<Escape>", lambda _: self.destroy())
        frame = ttk.Frame(self, padding=8)
        frame.pack(fill="both", expand=True)
        controls = ttk.Frame(frame)
        controls.pack(fill="x", pady=(0, 6))
        self.query = ttk.Entry(controls, width=25)
        self.query.pack(side="left", fill="x", expand=True)
        self.query.bind("<Return>", lambda _: self.search())
        self.search_button = ttk.Button(controls, text=tr("Search database"), command=self.search)
        self.search_button.pack(side="left", padx=4)
        self.add_button = ttk.Button(controls, text=tr("Create reference…"), command=self.create)
        self.add_button.pack(side="left")
        self.edit_button = ttk.Button(controls, text=tr("Edit…"), command=self.edit)
        self.edit_button.pack(side="left", padx=(4, 0))
        area = ttk.Frame(frame)
        area.pack(fill="both", expand=True)
        self.table = ttk.Treeview(area, columns=("name", "formula"), show="headings", selectmode="browse")
        for key, label, width in (("name", "Reference", 320), ("formula", "Formula", 140)):
            self.table.heading(key, text=tr(label))
            self.table.column(key, width=width, minwidth=70)
        scroll = ttk.Scrollbar(area, command=self.table.yview)
        self.table.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.table.pack(fill="both", expand=True)
        self.table.bind("<<TreeviewSelect>>", lambda _: self._buttons())
        self.table.bind("<Double-1>", lambda _: self.edit())
        footer = ttk.Frame(frame)
        footer.pack(fill="x", pady=(6, 0))
        self.status = ttk.Label(footer, wraplength=450, justify="left")
        self.status.pack(side="left", fill="x", expand=True)
        self.more_button = ttk.Button(footer, text=tr("More references"), command=lambda: self.search(more=True))
        self.more_button.pack(side="right")
        self._buttons()
        if create:
            self.after_idle(lambda: self.create(payload=payload))
        else:
            self.search()

    def _buttons(self):
        self.search_button.state(["disabled" if self._waiting else "!disabled"])
        self.add_button.state(["disabled" if self._waiting else "!disabled"])
        self.edit_button.state(["!disabled" if self.table.selection() and not self._waiting else "disabled"])
        self.more_button.state(["!disabled" if self._next_cursor and not self._waiting else "disabled"])

    def _submit(self, action, callback, **fields):
        if self._waiting:
            callback(None, "Wait for the current operation.")
            return
        view = self.host.read_view()
        receipt = self.host.submit(FrontendCommand(action, view.revision, **fields))
        if receipt.status != "accepted" or receipt.job is None:
            callback(None, receipt.message or "The reference request was superseded. Open the dialog again.")
            return
        self._waiting = True
        self._buttons()

        def poll():
            latest = self.host.read_view()
            job = next((job for job in latest.jobs if job.target == receipt.job), None)
            if job is not None and job.status in ("queued", "running"):
                self.after(35, poll)
                return
            self._waiting = False
            self._buttons()
            if job is None or job.status != "finished":
                callback(None, job.message if job and job.message else "The reference operation did not finish.")
            else:
                callback(latest, "")

        self.after(35, poll)

    def search(self, *, more=False):
        query = ReferenceSearchRequest(text=self.query.get().strip(), limit=100)
        if more and self._query == query and self._next_cursor:
            query = replace(query, cursor=self._next_cursor)
        self._query = replace(query, cursor=None)
        self._submit(SEARCH_REFERENCES, self._display, reference_source_id="user", reference_query=query)

    def _display(self, view, error):
        if error:
            self.status.configure(text=tr(error))
            return
        result = view.reference_search
        self._next_cursor = result.next_cursor
        self.table.delete(*self.table.get_children())
        self._cards.clear()
        for card in result.candidates:
            row = self.table.insert("", "end", values=(card.name or "", card.formula or ""))
            self._cards[row] = card
        message = f"{tr('References')}: {len(self._cards)}" if self._cards else tr("No matching cards in the User Library.")
        self.status.configure(text=message)
        self._buttons()

    def create(self, *, payload=None):
        if not self._waiting or payload is not None:
            self._show_editor(ReferenceCardDraft(payload=payload))

    def edit(self):
        selection = self.table.selection()
        card = self._cards.get(selection[0]) if selection else None
        if card is None or not card.revision:
            return

        def open_editor(view, error):
            if error:
                self.status.configure(text=tr(error))
            else:
                self._show_editor(ReferenceCardDraft(view.reference_edit))

        self._submit(OPEN_REFERENCE_EDIT, open_editor,
                     reference_edit_target=ReferenceEditTarget(card.key, card.revision))

    def _show_editor(self, draft):
        if self.editor is not None and self.editor.winfo_exists():
            self.editor.lift()
            return
        self.editor = ReferenceCardEditor(self, draft, self._save)

    def _save(self, payload, target, complete):
        try:
            fields = {"reference_json": json.dumps(payload, ensure_ascii=False, allow_nan=False)}
        except (TypeError, ValueError) as exc:
            complete(str(exc))
            return
        if target is not None:
            fields["reference_edit_target"] = target

        def saved(_view, error):
            complete(error)
            if not error:
                self.search()

        self._submit(UPDATE_REFERENCE if target is not None else CREATE_REFERENCE, saved, **fields)
