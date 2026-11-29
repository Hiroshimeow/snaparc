"""Owner-thread note mutations and single-shot persistence scheduling."""
import copy
import threading
from src.core.notes_metadata import validate_metadata
from src.core.notes_store import validate, new_document


class NotesTransitionError(RuntimeError):
    def __init__(self, stage):
        self.stage = stage
        super().__init__(f"Notes save failed {stage} transition; retry saving retained content")


class NotesController:
    def __init__(self, document, writer, schedule, cancel, clock, *, metadata=None):
        validate(document)
        self._document = copy.deepcopy(document)
        self.writer = writer
        self.schedule = schedule
        self.cancel = cancel
        self.clock = clock
        self.owner = threading.get_ident()
        self.lifecycle_lock = threading.RLock()
        self.revision = 0
        self._timer = None
        self._token = 0
        self.closed = False
        self._mutating = False
        self.last_dispatch = None
        if (metadata is None) != (writer.metadata is None):
            raise ValueError("Metadata document and writer stream must be paired")
        if metadata is not None:
            validate_metadata(metadata)
        self._metadata = copy.deepcopy(metadata)
        self.metadata_revision = 0
        self._meta_timer = None
        self._meta_token = 0
        self.join_failed = False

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

    def append_to_note(self, ident, text):
        self._assert_owner()
        payload = str(text or "").strip()
        if not payload:
            return False

        def change(doc):
            note = self._find(doc, ident)
            current = note["text"]
            separator = "" if not current or current.endswith("\n") else "\n"
            note["text"] = current + separator + payload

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

    @property
    def metadata(self):
        return copy.deepcopy(self._metadata)

    @property
    def metadata_dirty(self):
        return self._metadata is not None and self.writer.metadata.saved_revision < self.metadata_revision

    def _cancel_metadata(self):
        self._meta_token += 1
        timer, self._meta_timer = self._meta_timer, None
        if timer is not None:
            self.cancel(timer)

    def _submit_metadata(self):
        if self.metadata_dirty:
            self.writer.metadata.submit(self.metadata_revision, self._metadata)

    def update_metadata(self, **fields):
        self._assert_owner()
        self._assert_not_mutating()
        if self.closed or self._metadata is None:
            raise RuntimeError("Metadata unavailable")
        self._mutating = True
        try:
            candidate = self.metadata
            candidate.update(fields)
            validate_metadata(candidate)
            if candidate == self._metadata:
                return False
            self._metadata = candidate
            self.metadata_revision += 1
            self._cancel_metadata()
            token = self._meta_token
            def dispatch():
                self._assert_owner()
                if token != self._meta_token or self.closed:
                    return
                self._meta_timer = None
                self._meta_token += 1
                self._submit_metadata()
            self._meta_timer = self.schedule(3000, dispatch)
            return True
        finally:
            self._mutating = False

    def _flush(self, deadline):
        self._cancel()
        self._cancel_metadata()
        self._submit()
        self._submit_metadata()
        content_ok = self.writer.wait(self.revision, max(0, deadline-self.clock()))
        meta_ok = self._metadata is None or self.writer.metadata.wait(
            self.metadata_revision, max(0, deadline-self.clock()))
        return content_ok and meta_ok

    def flush(self, timeout=5):
        self._assert_owner()
        self._assert_not_mutating()
        if self.closed:
            return not self.dirty and not self.metadata_dirty
        self._mutating = True
        try:
            return self._flush(self.clock()+timeout)
        finally:
            self._mutating = False

    def close(self, timeout=5):
        self._assert_owner()
        self._assert_not_mutating()
        with self.lifecycle_lock:
            self._mutating = True
            try:
                deadline = self.clock()+timeout
                if not self.closed:
                    if not self._flush(deadline):
                        return False
                    self.closed = True
                result = self.writer.close(max(0, deadline-self.clock()))
                self.join_failed = not result
                return result
            finally:
                self._mutating = False
