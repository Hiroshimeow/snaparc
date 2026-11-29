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


class _Stream:
    def __init__(self, owner, save):
        self.owner = owner
        self.save = save
        self.pending = None
        self.inflight = None
        self.submitted = 0
        self.saved_revision = 0
        self.error = None

    def submit(self, revision, document):
        snapshot = copy.deepcopy(document)
        with self.owner._cv:
            if self.owner._closed or revision < self.submitted:
                raise RuntimeError("Writer closed or stale revision")
            if revision == self.submitted and (
                    self.saved_revision >= revision or
                    self.pending is not None or self.inflight is not None):
                return
            self.submitted = revision
            if self.pending is None:
                self.owner._ready.append(self)
            self.pending = (revision, snapshot)
            self.owner._cv.notify_all()

    def wait(self, revision, timeout=None):
        with self.owner._cv:
            def settled():
                if self.saved_revision >= revision:
                    return True
                eligible = ((self.pending is not None and self.pending[0] >= revision)
                            or (self.inflight is not None and self.inflight >= revision))
                return not eligible and (self.owner._closed or
                    (self.error is not None and self.error[0] >= revision))
            self.owner._cv.wait_for(settled, timeout)
            return self.saved_revision >= revision


class NotesWriter:
    """One serial worker, independent coalescing and barriers per stream."""
    def __init__(self, save, *, metadata_save=None, recovery_save=None):
        self._cv = threading.Condition()
        self._ready = []
        self._closed = False
        self._content = _Stream(self, save)
        self.metadata = _Stream(self, metadata_save) if metadata_save is not None else None
        self.recovery = _Stream(self, recovery_save) if recovery_save is not None else None
        self._streams = [
            self._content,
            *([self.metadata] if self.metadata is not None else []),
            *([self.recovery] if self.recovery is not None else []),
        ]
        self._thread = threading.Thread(target=self._run, name="StickyNotesWriter", daemon=True)
        self._thread.start()

    @property
    def saved_revision(self):
        return self._content.saved_revision

    @property
    def error(self):
        return self._content.error

    def submit(self, revision, document):
        return self._content.submit(revision, document)

    def wait(self, revision, timeout=None):
        return self._content.wait(revision, timeout)

    def _run(self):
        while True:
            with self._cv:
                self._cv.wait_for(lambda: self._ready or self._closed)
                if not self._ready:
                    return
                stream = self._ready.pop(0)
                revision, snapshot = stream.pending
                stream.pending = None
                stream.inflight = revision
            try:
                stream.save(snapshot)
            except Exception as exc:
                with self._cv:
                    stream.inflight = None
                    stream.error = (revision, exc)
                    self._cv.notify_all()
            else:
                with self._cv:
                    stream.inflight = None
                    stream.saved_revision = revision
                    stream.error = None
                    self._cv.notify_all()

    def close(self, timeout=5):
        with self._cv:
            self._closed = True
            self._cv.notify_all()
        self._thread.join(timeout)
        return not self._thread.is_alive() and all(
            s.saved_revision >= s.submitted for s in self._streams)
