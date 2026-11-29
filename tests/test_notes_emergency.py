import copy
import os
import threading

import pytest

from src.core.notes_emergency import (
    RecoverySnapshotStore,
    build_recovery_snapshot,
)
from src.core.notes_metadata import NotesMetadataStore
from src.core.notes_store import NotesStore, NotesWriter


def _snapshot(document, metadata, **overrides):
    values = {
        "content_revision": 2,
        "content_saved_revision": 0,
        "metadata_revision": 1,
        "metadata_saved_revision": 0,
        "latest_source": "editor",
        "latest_verified": True,
        "editor_error": None,
    }
    values.update(overrides)
    return build_recovery_snapshot(document, metadata, **values)


def test_emergency_snapshot_uses_existing_serial_writer_after_inflight_content(tmp_path):
    content = NotesStore(tmp_path)
    metadata = NotesMetadataStore(tmp_path)
    document, meta = content.load(), metadata.load()
    recovery = RecoverySnapshotStore(tmp_path)
    entered, release = threading.Event(), threading.Event()
    calls = []

    def save_content(snapshot):
        calls.append(("content", threading.get_ident()))
        entered.set()
        assert release.wait(5)
        content.save(snapshot)

    def save_recovery(snapshot):
        calls.append(("recovery", threading.get_ident()))
        return recovery.save(snapshot)

    writer = NotesWriter(
        save_content,
        metadata_save=metadata.save,
        recovery_save=save_recovery,
    )
    try:
        document["draft"]["text"] = "ordinary in flight"
        writer.submit(1, document)
        assert entered.wait(2)

        latest = copy.deepcopy(document)
        latest["draft"]["text"] = "Tiếng Việt – dữ liệu mới nhất 🐉"
        snapshot = _snapshot(latest, meta)
        writer.recovery.submit(1, snapshot)

        assert recovery.discover() == []
        assert not writer.recovery.wait(1, .05)
        release.set()
        assert writer.wait(1, 3)
        assert writer.recovery.wait(1, 3)

        candidates = recovery.discover()
        assert len(candidates) == 1 and candidates[0].valid
        assert recovery.load(candidates[0].path) == snapshot
        assert [kind for kind, _ in calls] == ["content", "recovery"]
        assert len({thread_id for _, thread_id in calls}) == 1
    finally:
        release.set()
        writer.close()


def test_failed_emergency_replace_is_not_verified_and_preserves_primary_files(tmp_path, monkeypatch):
    content = NotesStore(tmp_path)
    metadata = NotesMetadataStore(tmp_path)
    document, meta = content.load(), metadata.load()
    document["draft"]["text"] = "primary"
    content.save(document)
    metadata.save(meta)
    original_content = content.path.read_bytes()
    original_metadata = metadata.path.read_bytes()
    recovery = RecoverySnapshotStore(tmp_path)
    snapshot = _snapshot(document, meta)
    target = recovery.path_for(snapshot["snapshot_id"])

    def fail_replace(source, destination):
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", fail_replace)
    writer = NotesWriter(
        content.save,
        metadata_save=metadata.save,
        recovery_save=recovery.save,
    )
    try:
        writer.recovery.submit(1, snapshot)
        assert not writer.recovery.wait(1, 2)
        assert writer.recovery.error and "replace failed" in str(writer.recovery.error[1])
        assert not target.exists()
        assert content.path.read_bytes() == original_content
        assert metadata.path.read_bytes() == original_metadata
        assert not list(tmp_path.glob(".recovery-*.tmp"))
    finally:
        writer.close()


def test_readback_mismatch_keeps_emergency_stream_failed(tmp_path, monkeypatch):
    content = NotesStore(tmp_path)
    metadata = NotesMetadataStore(tmp_path)
    document, meta = content.load(), metadata.load()
    recovery = RecoverySnapshotStore(tmp_path)
    snapshot = _snapshot(document, meta)
    real_load = recovery.load

    def wrong_readback(path):
        value = real_load(path)
        value["content_revision"] += 1
        return value

    monkeypatch.setattr(recovery, "load", wrong_readback)
    writer = NotesWriter(
        content.save,
        metadata_save=metadata.save,
        recovery_save=recovery.save,
    )
    try:
        writer.recovery.submit(1, snapshot)
        assert not writer.recovery.wait(1, 2)
        assert writer.recovery.error
        assert "readback" in str(writer.recovery.error[1]).lower()
        assert recovery.path_for(snapshot["snapshot_id"]).exists()
    finally:
        writer.close()


def test_discovery_and_explicit_import_preserve_corrupt_originals(tmp_path):
    content = NotesStore(tmp_path)
    metadata = NotesMetadataStore(tmp_path)
    old_document, old_meta = content.load(), metadata.load()
    old_document["draft"]["text"] = "old primary"
    old_meta["x"] = -321
    content.save(old_document)
    metadata.save(old_meta)
    old_meta_bytes = metadata.path.read_bytes()

    recovered_document = copy.deepcopy(old_document)
    recovered_document["draft"]["text"] = "Khôi phục tiếng Việt 🐉"
    recovered_meta = copy.deepcopy(old_meta)
    recovered_meta["x"] = 777
    recovery = RecoverySnapshotStore(tmp_path)
    snapshot = _snapshot(
        recovered_document,
        recovered_meta,
        content_revision=9,
        content_saved_revision=3,
        metadata_revision=4,
        metadata_saved_revision=2,
    )
    path = recovery.save(snapshot)

    corrupt = b'{"version":1,"draft":'
    content.path.write_bytes(corrupt)
    candidates = recovery.discover()
    assert [(candidate.path, candidate.valid) for candidate in candidates] == [(path, True)]

    result = recovery.import_snapshot(path)
    assert path.exists(), "Explicit import must not consume the emergency evidence"
    assert result.notes_backup.read_bytes() == corrupt
    assert result.metadata_backup.read_bytes() == old_meta_bytes
    assert NotesStore(tmp_path).load() == recovered_document
    assert NotesMetadataStore(tmp_path).load() == recovered_meta


def test_explicit_import_rejects_snapshot_outside_owned_notes_directory(tmp_path):
    owned = tmp_path / "owned"
    other = tmp_path / "other"
    owned.mkdir()
    other.mkdir()
    recovery = RecoverySnapshotStore(owned)
    outside = other / "recovery-deadbeef.json"
    outside.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="owned Notes directory"):
        recovery.import_snapshot(outside)
