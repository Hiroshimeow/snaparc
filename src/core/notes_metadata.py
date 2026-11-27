"""Separate versioned Sticky Notes window metadata."""
import copy
import json
import os
from pathlib import Path
import tempfile
from src.core.notes_store import RecoveryRequired, _unique_members


def validate_metadata(doc):
    if not isinstance(doc, dict) or set(doc) != {"version","x","y","width","height","theme"}:
        raise ValueError("Invalid Notes metadata fields")
    if any(type(doc[k]) is not int for k in ("version","x","y","width","height")):
        raise ValueError("Invalid Notes metadata types")
    if doc["version"] != 1 or not all(-2147483648 <= doc[k] <= 2147483647 for k in ("x","y")):
        raise ValueError("Invalid Notes metadata version or position")
    if not all(1 <= doc[k] <= 32768 for k in ("width","height")) or doc["theme"] not in ("dark","light"):
        raise ValueError("Invalid Notes metadata dimensions or theme")


class NotesMetadataStore:
    def __init__(self, directory):
        self.path = Path(directory) / "metadata.json"
        self._loaded = False
        self._blocked = False
        self._saved = None

    def load(self):
        if self._blocked:
            raise RecoveryRequired("Notes metadata requires explicit recovery")
        try:
            try:
                raw = self.path.read_text(encoding="utf-8")
            except FileNotFoundError:
                doc = {"version":1,"x":100,"y":100,"width":400,"height":200,"theme":"dark"}
                self._saved = None
            else:
                doc = json.loads(raw, object_pairs_hook=_unique_members)
                validate_metadata(doc)
                self._saved = copy.deepcopy(doc)
        except (OSError, ValueError, TypeError, RecursionError) as exc:
            self._blocked = True
            raise RecoveryRequired("Original Notes metadata preserved") from exc
        self._loaded = True
        return doc

    def save(self, doc):
        if not self._loaded or self._blocked:
            raise RecoveryRequired("Load valid Notes metadata before saving")
        validate_metadata(doc)
        if doc == self._saved:
            return False
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=self.path.parent, prefix=".metadata-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(doc, stream, ensure_ascii=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(name, self.path)
            self._saved = copy.deepcopy(doc)
        finally:
            if os.path.exists(name):
                os.unlink(name)
        return True
