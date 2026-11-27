"""Isolated Sticky Notes storage and serial revision writer."""
import copy
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import uuid


class RecoveryRequired(RuntimeError):
    pass


def new_document():
    return {"version": 1, "draft": {"id": uuid.uuid4().hex, "text": "", "title": ""},
            "archive": [], "active_id": None}


def _unique_members(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object member")
        result[key] = value
    return result


def validate(doc):
    if not isinstance(doc, dict) or set(doc) != {"version", "draft", "archive", "active_id"} or type(doc["version"]) is not int or doc["version"] != 1:
        raise ValueError("Invalid notes schema")
    if not isinstance(doc["archive"], list):
        raise ValueError("Invalid archive")
    ids = set()
    for note in [doc["draft"], *doc["archive"]]:
        if not isinstance(note, dict) or set(note) != {"id", "text", "title"} or not all(isinstance(v, str) for v in note.values()):
            raise ValueError("Invalid note")
        ident = note["id"]
        if uuid.UUID(hex=ident).hex != ident or ident in ids:
            raise ValueError("Invalid or duplicate note identity")
        ids.add(ident)
    if doc["active_id"] is not None and doc["active_id"] not in ids:
        raise ValueError("Invalid active identity")


class NotesStore:
    def __init__(self, directory):
        self.path = Path(directory) / "notes.json"
        self._loaded = False
        self._blocked = False

    def load(self):
        if self._blocked:
            raise RecoveryRequired("Notes require explicit recovery")
        try:
            try:
                raw = self.path.read_text(encoding="utf-8")
            except FileNotFoundError:
                doc = new_document()
            else:
                doc = json.loads(raw, object_pairs_hook=_unique_members)
                validate(doc)
        except (OSError, ValueError, TypeError) as exc:
            self._blocked = True
            raise RecoveryRequired("Original notes preserved; recovery required") from exc
        self._loaded = True
        return doc

    def save(self, doc):
        if self._blocked or not self._loaded:
            raise RecoveryRequired("Load and validate notes before saving")
        validate(doc)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=self.path.parent, prefix=".notes-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(doc, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.path)
        finally:
            if os.path.exists(name):
                os.unlink(name)


class NotesWriter:
    """One serial worker; latest pending immutable snapshot supersedes older pending."""
    def __init__(self, save):
        self._save = save
        self._cv = threading.Condition()
        self._pending = None
        self._inflight = None
        self._submitted = 0
        self.saved_revision = 0
        self.error = None
        self._closed = False
        self._thread = threading.Thread(target=self._run, name="StickyNotesWriter", daemon=True)
        self._thread.start()

    def submit(self, revision, document):
        snapshot = copy.deepcopy(document)
        with self._cv:
            if self._closed or revision < self._submitted:
                raise RuntimeError("Writer closed or stale revision")
            if revision == self._submitted and (
                    self.saved_revision >= revision or
                    self._pending is not None or self._inflight is not None):
                return
            self._submitted = revision
            self._pending = (revision, snapshot)
            self._cv.notify_all()

    def _run(self):
        while True:
            with self._cv:
                self._cv.wait_for(lambda: self._pending is not None or self._closed)
                if self._pending is None:
                    return
                revision, snapshot = self._pending
                self._pending = None
                self._inflight = revision
            try:
                self._save(snapshot)
            except Exception as exc:
                with self._cv:
                    self._inflight = None
                    self.error = (revision, exc)
                    self._cv.notify_all()
            else:
                with self._cv:
                    self._inflight = None
                    self.saved_revision = revision
                    self.error = None
                    self._cv.notify_all()

    def wait(self, revision, timeout=None):
        with self._cv:
            def settled():
                if self.saved_revision >= revision:
                    return True
                eligible = ((self._pending is not None and self._pending[0] >= revision)
                            or (self._inflight is not None and self._inflight >= revision))
                return not eligible and (self._closed or
                    (self.error is not None and self.error[0] >= revision))
            self._cv.wait_for(settled, timeout)
            return self.saved_revision >= revision

    def close(self, timeout=5):
        with self._cv:
            self._closed = True
            self._cv.notify_all()
        self._thread.join(timeout)
        return not self._thread.is_alive() and self.saved_revision >= self._submitted
