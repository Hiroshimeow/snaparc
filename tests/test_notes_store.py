import json
import threading
import pytest
from src.core.notes_store import NotesStore, NotesWriter, new_document, RecoveryRequired

def test_restart_and_corrupt_preservation(tmp_path):
    store = NotesStore(tmp_path)
    doc = store.load()
    note_id = doc["draft"]["id"]
    doc["draft"]["text"] = "Vietnamese text"
    store.save(doc)
    assert NotesStore(tmp_path).load() == doc
    assert doc["draft"]["id"] == note_id
    store.path.write_bytes(b"broken")
    other = NotesStore(tmp_path)
    with pytest.raises(RecoveryRequired):
        other.load()
    with pytest.raises(RecoveryRequired):
        other.save(new_document())
    assert store.path.read_bytes() == b"broken"

def test_serial_writer_coalesces_and_copies(tmp_path):
    store = NotesStore(tmp_path)
    doc = store.load()
    entered, release = threading.Event(), threading.Event()
    saved = []
    def slow(snapshot):
        entered.set()
        assert release.wait(5)
        saved.append(snapshot["draft"]["text"])
        store.save(snapshot)
    writer = NotesWriter(slow)
    try:
        doc["draft"]["text"] = "one"
        writer.submit(1, doc)
        assert entered.wait(5)
        doc["draft"]["text"] = "two"
        writer.submit(2, doc)
        doc["draft"]["text"] = "three"
        writer.submit(3, doc)
        doc["draft"]["text"] = "mutated"
        release.set()
        assert writer.wait(3, 5)
        assert saved == ["one", "three"]
        assert NotesStore(tmp_path).load()["draft"]["text"] == "three"
    finally:
        release.set()
        writer.close()
