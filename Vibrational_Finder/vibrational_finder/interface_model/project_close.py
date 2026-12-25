"""Project close protocol for interactive frontends, independent of widgets."""
from dataclasses import dataclass
from typing import ClassVar


@dataclass
class ProjectClose:
    title: ClassVar[str] = "Unsaved project"
    question: ClassVar[str] = "Save changes before you close the project?"
    pending: bool = False

    def request(self, *, needs_save, revision, ask, save):
        """Return permission to close now. True/False/None mean Save/Discard/Cancel."""
        if self.pending:
            return False
        if not needs_save:
            return True
        before = revision()
        choice = ask(self.title, self.question)
        if choice is None or before != revision():
            return False
        if choice is False:
            return True
        self.pending = True
        try:
            if not save():
                self.abort()
        except Exception:
            self.abort()
            raise
        return False

    def abort(self):
        self.pending = False

    def saved(self, needs_save):
        """Only the requested save can finish closing, and only if still current."""
        pending = self.pending
        self.abort()
        return pending and not needs_save
