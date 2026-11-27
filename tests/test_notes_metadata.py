import json
import threading
import pytest

from src.core.notes_store import NotesStore, NotesWriter, RecoveryRequired
from src.core.notes_metadata import NotesMetadataStore


def test_metadata_restart_and_unchanged(tmp_path, monkeypatch):
    store = NotesMetadataStore(tmp_path)
    doc = store.load()
    doc.update(x=-1200, y=-30, width=450, height=280, theme="light")
    assert store.save(doc)
    assert NotesMetadataStore(tmp_path).load() == doc
    def fail(*args):
        raise AssertionError("unchanged metadata replaced")
    monkeypatch.setattr("os.replace", fail)
    assert not store.save(doc)
    assert not (tmp_path / "notes.json").exists()


@pytest.mark.parametrize("raw", [
    b'{"version":1, "version":1}',
    b'{"version":1',
    b'{"version":true,"x":0,"y":0,"width":200,"height":200,"theme":"dark"}',
    b'{"version":1,"x":true,"y":0,"width":200,"height":200,"theme":"dark"}',
    b'{"version":1,"x":0,"y":0,"width":0,"height":200,"theme":"dark"}',
    b'{"version":1,"x":0,"y":0,"width":200,"height":200,"theme":"unknown"}',
])
def test_metadata_corruption_guard(tmp_path, raw):
    store = NotesMetadataStore(tmp_path)
    defaults = store.load()
    store.path.write_bytes(raw)
    with pytest.raises(RecoveryRequired):
        store.load()
    with pytest.raises(RecoveryRequired):
        store.save(defaults)
    assert store.path.read_bytes() == raw
    assert list(tmp_path.iterdir()) == [store.path]


def test_metadata_failed_replace(tmp_path, monkeypatch):
    store = NotesMetadataStore(tmp_path)
    doc = store.load()
    store.save(doc)
    old = store.path.read_bytes()
    doc["x"] = -50
    def fail(*args):
        raise OSError("replace failed")
    monkeypatch.setattr("os.replace", fail)
    with pytest.raises(OSError):
        store.save(doc)
    assert store.path.read_bytes() == old
    assert list(tmp_path.iterdir()) == [store.path]


def test_serial_independent_streams(tmp_path):
    content = NotesStore(tmp_path)
    metadata = NotesMetadataStore(tmp_path)
    doc, meta = content.load(), metadata.load()
    entered, release = threading.Event(), threading.Event()
    calls = []
    def save_content(snapshot):
        calls.append(("content", threading.get_ident(), snapshot["draft"]["text"]))
        entered.set()
        assert release.wait(5)
        content.save(snapshot)
    def save_meta(snapshot):
        calls.append(("meta", threading.get_ident(), snapshot["x"]))
        metadata.save(snapshot)
    writer = NotesWriter(save_content, metadata_save=save_meta)
    stream = writer.metadata
    try:
        doc["draft"]["text"] = "first"
        writer.submit(1, doc)
        assert entered.wait(2)
        meta["x"] = -10
        stream.submit(1, meta)
        meta["x"] = -20
        stream.submit(2, meta)
        doc["draft"]["text"] = "latest"
        writer.submit(2, doc)
        meta["x"] = -99
        assert not stream.wait(2, .01)
        assert stream.saved_revision == writer.saved_revision == 0
        release.set()
        assert stream.wait(2, 3) and writer.wait(2, 3)
        assert [(x[0], x[2]) for x in calls] == [("content","first"), ("meta",-20), ("content","latest")]
        assert len({x[1] for x in calls}) == 1
        assert metadata.load()["x"] == -20
        assert content.load()["draft"]["text"] == "latest"
        assert writer.close()
    finally:
        release.set()
        writer.close()


def test_stream_failure_isolation_and_retry(tmp_path):
    content, metadata = NotesStore(tmp_path), NotesMetadataStore(tmp_path)
    doc, meta = content.load(), metadata.load()
    failed = [True]
    def save_meta(snapshot):
        if failed[0]:
            raise OSError("metadata failure")
        metadata.save(snapshot)
    writer = NotesWriter(content.save, metadata_save=save_meta)
    try:
        stream = writer.metadata
        stream.submit(1, meta)
        writer.submit(1, doc)
        assert writer.wait(1, 3)
        assert not stream.wait(1, 3)
        assert stream.error and writer.error is None
        assert stream.saved_revision == 0
        failed[0] = False
        stream.submit(1, meta)
        assert stream.wait(1, 3)
        assert writer.close()
    finally:
        writer.close()
