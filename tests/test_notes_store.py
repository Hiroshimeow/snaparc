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

@pytest.mark.parametrize("latest", [1, 2])
def test_wait_ignores_superseded_failure(latest):
    entered, release = threading.Event(), threading.Event()
    calls = []
    def save(doc):
        calls.append(doc)
        if len(calls) == 1:
            raise OSError("old attempt")
        entered.set()
        assert release.wait(5)
    writer = NotesWriter(save)
    doc = new_document()
    try:
        writer.submit(1, doc)
        assert not writer.wait(1, 2)
        writer.submit(latest, doc)
        assert entered.wait(2)
        # A waiter must remain blocked until the eligible retry completes.
        done = threading.Event()
        result = []
        def wait():
            result.append(writer.wait(1, 3))
            done.set()
        waiter = threading.Thread(target=wait)
        waiter.start()
        try:
            assert not done.wait(.15)
        finally:
            release.set()
            waiter.join(4)
        assert result == [True]
        assert writer.wait(latest, 2)
    finally:
        release.set()
        writer.close()

@pytest.mark.parametrize("member", ["draft_text", "version", "draft", "archive", "active_id", "archive_id", "archive_title"])
def test_duplicate_json_members_preserve_original(tmp_path, member):
    store = NotesStore(tmp_path)
    doc = store.load()
    doc["draft"]["text"] = "kept"
    doc["archive"].append(new_document()["draft"])
    store.save(doc)
    raw = store.path.read_text(encoding="utf-8")
    if member == "draft_text":
        raw = raw.replace('"text": "kept"', '"text": "conflict", "text": "kept"', 1)
    elif member.startswith("archive_"):
        key = member.removeprefix("archive_")
        encoded = json.dumps(doc["archive"][0][key])
        token = json.dumps(key) + ": " + encoded
        start = raw.index('"archive":')
        raw = raw[:start] + raw[start:].replace(token, json.dumps(key) + ': "conflict", ' + token, 1)
    else:
        raw = raw.replace("{", "{" + json.dumps(member) + ": null, ", 1)
    original = raw.encode("utf-8")
    store.path.write_bytes(original)
    fresh = NotesStore(tmp_path)
    with pytest.raises(RecoveryRequired):
        fresh.load()
    with pytest.raises(RecoveryRequired):
        fresh.save(doc)
    with pytest.raises(RecoveryRequired):
        fresh.load()
    assert store.path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [store.path]
