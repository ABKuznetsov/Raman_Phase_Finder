"""One note for the currently selected project tree object."""
import tkinter as tk
from tkinter import ttk

from vibrational_finder.interface_model.language import tr
from vibrational_finder.interface_model.project_tree_edit import NOTE_TITLES
from vibrational_finder.plugin_api.frontend import SET_PROJECT_NOTE
from .language import watch


class ProjectNotes:
    def __init__(self, left, desktop):
        self.desktop = desktop
        self.target = self.pending = None
        self.saved = ""
        self.opened = True
        self.ratio = .73
        ttk.Style(left).configure("ProjectNotes.TPanedwindow", background="#491424")
        self.split = ttk.Panedwindow(left, orient="vertical", style="ProjectNotes.TPanedwindow")
        self.split.pack(fill="both", expand=True)
        top = ttk.Frame(self.split)
        self.split.add(top, weight=3)
        self.tree = ttk.Treeview(top, show="tree", selectmode="browse")
        self.lower = ttk.Frame(self.split, relief="solid", borderwidth=1)
        self.split.add(self.lower, weight=1)
        self.toggle = ttk.Button(self.lower, command=self._toggle)
        self.toggle.pack(fill="x")
        self.editor = tk.Text(self.lower, width=1, height=4, wrap="word", undo=True,
                              padx=9, pady=7, borderwidth=0, highlightthickness=0)
        self.editor.pack(fill="both", expand=True)
        self.editor.bind("<<Modified>>", self._modified)
        self.editor.bind("<FocusOut>", lambda _: self.flush())
        self.split.bind("<Map>", lambda _: self.split.after_idle(self._size))
        watch(self.toggle, "notes", lambda _: self._translate())

    def _translate(self):
        title = NOTE_TITLES[self.target.kind] if self.target else "Notes"
        self.toggle.configure(text=("▾ " if self.opened else "▸ ") + tr(title))

    def _size(self):
        if self.opened:
            self.split.sashpos(0, round(self.split.winfo_height() * self.ratio))

    def _toggle(self):
        if self.opened:
            self.flush()
            self.ratio = self.split.sashpos(0) / max(1, self.split.winfo_height())
            self.editor.pack_forget()
            self.split.pane(self.lower, weight=0)
            self.split.sashpos(0, self.split.winfo_height() - self.toggle.winfo_reqheight() - 8)
        else:
            self.editor.pack(fill="both", expand=True)
            self.split.pane(self.lower, weight=1)
            self.split.after_idle(self._size)
        self.opened = not self.opened
        self._translate()

    def _modified(self, _):
        if self.editor.edit_modified():
            self.editor.edit_modified(False)
            if self.pending:
                self.editor.after_cancel(self.pending)
            self.pending = self.editor.after(650, self.flush)

    def flush(self):
        if self.pending:
            self.editor.after_cancel(self.pending)
            self.pending = None
        text = self.editor.get("1.0", "end-1c")
        if self.target and text != self.saved:
            if not self.desktop._submit(SET_PROJECT_NOTE, targets=(self.target,), parameters={"text": text}):
                return False
            self.saved = text
            self.desktop.refresh()
        return True

    def sync(self):
        tree = self.tree
        iid = tree.focus()
        items = self.desktop._tree_items
        node = items.get(iid)
        target = node.target if node else None
        if target != self.target and not self.flush():
            return
        text = node.note if node else ""
        if target != self.target or text != self.saved:
            self.target, self.saved = target, text
            self.editor.configure(state="normal")
            self.editor.delete("1.0", "end")
            self.editor.insert("1.0", text)
            self.editor.edit_reset()
            self.editor.edit_modified(False)
        enabled = target and SET_PROJECT_NOTE in self.desktop.active_actions
        self.editor.configure(state="normal" if enabled else "disabled")
        self._translate()
