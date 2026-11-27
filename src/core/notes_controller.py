"""Owner-thread note mutations and single-shot persistence scheduling."""
import copy
import threading
from src.core.notes_store import validate, new_document


class NotesTransitionError(RuntimeError):
    def __init__(self, stage):
        self.stage = stage
        super().__init__(f"Notes save failed {stage} transition; retry saving retained content")


class NotesController:
    def __init__(self, document, writer, schedule, cancel, clock):
        validate(document)
        self._document = copy.deepcopy(document)
        self.writer = writer
        self.schedule = schedule
        self.cancel = cancel
        self.clock = clock
        self.owner = threading.get_ident()
        self.revision = 0
        self._timer = None
        self._token = 0
        self.closed = False
        self._mutating = False
        self.last_dispatch = None

    def _assert_owner(self):
        if threading.get_ident() != self.owner:
            raise RuntimeError("Notes controller requires owner thread")

    @property
    def document(self):
        return copy.deepcopy(self._document)

    @property
    def dirty(self):
        return self.writer.saved_revision < self.revision

    def _cancel(self):
        self._token += 1
        timer, self._timer = self._timer, None
        if timer is not None:
            self.cancel(timer)

    def _assert_not_mutating(self):
        if self._mutating:
            raise RuntimeError("Reentrant operation during Notes mutation")

    def mutate(self, change):
        self._assert_owner()
        self._assert_not_mutating()
        self._mutating = True
        try:
            return self._mutate(change)
        finally:
            self._mutating = False

    def _mutate(self, change):
        if self.closed:
            raise RuntimeError("Notes controller closed")
        candidate = self.document
        change(candidate)
        validate(candidate)
        if candidate == self._document:
            return False
        self._document = copy.deepcopy(candidate)
        self.revision += 1
        self._cancel()
        token = self._token
        def dispatch():
            if token != self._token or self.closed:
                return
            self._assert_owner()
            self._timer = None
            self._token += 1
            self._submit()
        self._timer = self.schedule(3000, dispatch)
        return True

    def edit(self, text):
        def change(doc):
            ident = doc["active_id"]
            note = next(n for n in [doc["draft"], *doc["archive"]]
                        if n["id"] == (ident or doc["draft"]["id"]))
            note["text"] = text
        return self.mutate(change)

    @staticmethod
    def _find(doc, ident):
        for note in [doc["draft"], *doc["archive"]]:
            if note["id"] == ident:
                return note
        raise ValueError("Unknown note identity")

    def _transition(self, change, timeout):
        self._assert_owner()
        self._assert_not_mutating()
        if self.closed:
            raise RuntimeError("Notes controller closed")
        self._mutating = True
        try:
            candidate = self.document
            change(candidate)
            validate(candidate)
            if candidate == self._document:
                return False
            self._cancel()
            self._submit()
            if not self.writer.wait(self.revision, timeout):
                raise NotesTransitionError("before")
            self._document = copy.deepcopy(candidate)
            self.revision += 1
            self._submit()
            if not self.writer.wait(self.revision, timeout):
                raise NotesTransitionError("after")
            return True
        finally:
            self._mutating = False

    def pin(self, ident, timeout=5):
        def change(doc):
            note = self._find(doc, ident)
            if note is not doc["draft"]:
                return
            doc["archive"].append(note)
            doc["draft"] = new_document()["draft"]
            doc["active_id"] = ident
        return self._transition(change, timeout)

    def reopen(self, ident, timeout=5):
        def change(doc):
            self._find(doc, ident)
            if ident != (doc["active_id"] or doc["draft"]["id"]):
                doc["active_id"] = ident
        return self._transition(change, timeout)

    def rename(self, ident, title, timeout=5):
        def change(doc):
            self._find(doc, ident)["title"] = title
        return self._transition(change, timeout)

    def unpin(self, ident, timeout=5, *, protected_ids=()):
        def change(doc):
            note = self._find(doc, ident)
            draft = doc["draft"]
            if note is draft:
                return
            if draft["text"] or draft["title"] or draft["id"] in protected_ids:
                raise ValueError("Preserve or pin the existing draft before unpinning")
            doc["archive"].remove(note)
            doc["draft"] = note
            doc["active_id"] = ident
        return self._transition(change, timeout)

    def _submit(self):
        if self.dirty:
            self.writer.submit(self.revision, self._document)
            self.last_dispatch = self.clock()

    def flush(self, timeout=5):
        self._assert_owner()
        self._assert_not_mutating()
        if self.closed:
            return not self.dirty
        self._cancel()
        self._submit()
        return self.writer.wait(self.revision, timeout)

    def close(self, timeout=5):
        self._assert_owner()
        self._assert_not_mutating()
        if self.closed:
            return self.writer.close(timeout)
        if not self.flush(timeout):
            return False
        self.closed = True
        return self.writer.close(timeout)
