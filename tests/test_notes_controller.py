import threading
from src.core.notes_store import NotesStore, NotesWriter
from src.core.notes_controller import NotesController

class Clock:
    def __init__(self):
        self.now = 0
        self.jobs = {}
        self.seq = 0
    def schedule(self, ms, cb):
        self.seq += 1
        self.jobs[self.seq] = (self.now + ms, cb)
        return self.seq
    def cancel(self, job):
        self.jobs.pop(job, None)
    def advance(self, ms):
        self.now += ms
        for key, (deadline, cb) in list(self.jobs.items()):
            if deadline <= self.now and key in self.jobs:
                del self.jobs[key]
                cb()

def test_debounce_and_flush(tmp_path):
    store = NotesStore(tmp_path)
    doc = store.load()
    writer = NotesWriter(store.save)
    clock = Clock()
    c = NotesController(doc, writer, clock.schedule, clock.cancel, lambda: clock.now / 1000)
    try:
        c.edit("one")
        stale = next(iter(clock.jobs.values()))[1]
        clock.advance(2999)
        assert not store.path.exists()
        c.edit("two")
        stale()
        clock.advance(2999)
        assert not store.path.exists()
        c.edit("two")
        clock.advance(1)
        assert writer.wait(2, 3)
        assert not c.dirty
        assert store.load()["draft"]["text"] == "two"
        assert not clock.jobs
        c.edit("three")
        assert c.flush(3)
        assert not clock.jobs
        assert store.load()["draft"]["text"] == "three"
        assert c.close(3)
    finally:
        writer.close()

def test_failed_flush_keeps_admission(tmp_path):
    store = NotesStore(tmp_path)
    doc = store.load()
    fail = [True]
    def save(snapshot):
        if fail[0]:
            raise OSError("injected")
        store.save(snapshot)
    writer = NotesWriter(save)
    clock = Clock()
    c = NotesController(doc, writer, clock.schedule, clock.cancel, lambda: clock.now / 1000)
    try:
        c.edit("retain me")
        assert not c.close(2)
        assert c.dirty
        fail[0] = False
        assert c.close(2)
        assert store.load()["draft"]["text"] == "retain me"
    finally:
        writer.close()

def test_slow_save_and_close_timeout(tmp_path):
    store = NotesStore(tmp_path)
    entered, release = threading.Event(), threading.Event()
    def save(snapshot):
        entered.set()
        assert release.wait(5)
        store.save(snapshot)
    writer = NotesWriter(save)
    clock = Clock()
    c = NotesController(store.load(), writer, clock.schedule, clock.cancel, lambda: clock.now / 1000)
    try:
        c.edit("old")
        clock.advance(3000)
        assert entered.wait(2)
        c.edit("new")
        assert not c.close(.01)
        assert c.dirty and not c.closed
        release.set()
        assert c.close(3)
        assert store.load()["draft"]["text"] == "new"
    finally:
        release.set()
        writer.close()

import pytest

@pytest.mark.parametrize("operation", ["edit", "mutate", "flush", "close"])
def test_mutation_reentry_is_transactional(tmp_path, operation):
    store = NotesStore(tmp_path)
    writer = NotesWriter(store.save)
    clock = Clock()
    c = NotesController(store.load(), writer, clock.schedule, clock.cancel, lambda: clock.now / 1000)
    try:
        c.edit("existing")
        before = c.document
        jobs = dict(clock.jobs)
        def change(doc):
            doc["draft"]["title"] = "outer"
            actions = {"edit": lambda: c.edit("inner"),
                       "mutate": lambda: c.mutate(lambda d: None),
                       "flush": lambda: c.flush(1),
                       "close": lambda: c.close(1)}
            actions[operation]()
        with pytest.raises(RuntimeError, match="mutation"):
            c.mutate(change)
        assert c.document == before and c.revision == 1
        assert clock.jobs == jobs and not c.closed
        assert c.edit("next")
        assert c.flush(2)
        assert store.load()["draft"]["text"] == "next"
    finally:
        writer.close()

def test_mutation_guard_releases_after_exception(tmp_path):
    store = NotesStore(tmp_path)
    writer = NotesWriter(store.save)
    clock = Clock()
    c = NotesController(store.load(), writer, clock.schedule, clock.cancel, lambda: clock.now / 1000)
    try:
        def fail(doc):
            doc["draft"]["text"] = "discarded"
            raise ValueError("injected")
        with pytest.raises(ValueError):
            c.mutate(fail)
        assert c.revision == 0 and not clock.jobs
        assert c.edit("accepted")
        assert c.close(2)
    finally:
        writer.close()

def test_archive_identity_and_restart(tmp_path):
    store = NotesStore(tmp_path)
    calls = []
    def save(doc):
        calls.append(doc)
        store.save(doc)
    writer = NotesWriter(save)
    clock = Clock()
    c = NotesController(store.load(), writer, clock.schedule, clock.cancel, lambda: clock.now / 1000)
    try:
        original = c.document["draft"]["id"]
        c.edit("Ti\u1ebfng Vi\u1ec7t")
        assert c.pin(original)
        blank = c.document["draft"]["id"]
        assert blank != original and c.document["active_id"] == original
        assert c.document["archive"][0]["id"] == original
        assert c.document["archive"][0]["text"] == "Ti\u1ebfng Vi\u1ec7t"
        assert not c.dirty and not clock.jobs
        count = len(calls)
        assert not c.pin(original)
        assert not c.reopen(original)
        assert len(calls) == count
        assert c.reopen(blank)
        assert c.rename(original, "Ghi ch\u00fa")
        assert c.document["active_id"] == blank
        assert c.document["archive"][0]["title"] == "Ghi ch\u00fa"
        assert c.unpin(original)
        assert c.document["draft"]["id"] == original
        assert c.document["active_id"] == original
        assert not c.document["archive"]
        assert c.document["draft"]["text"] == "Ti\u1ebfng Vi\u1ec7t"
        assert c.close(3)
        assert NotesStore(tmp_path).load() == c.document
    finally:
        writer.close()


def test_append_to_note_targets_stable_identity_with_single_separator(tmp_path):
    store = NotesStore(tmp_path)
    writer = NotesWriter(store.save)
    clock = Clock()
    c = NotesController(store.load(), writer, clock.schedule, clock.cancel, lambda: clock.now / 1000)
    try:
        first = c.document["draft"]["id"]
        c.edit("existing")
        c.pin(first)
        second = c.document["draft"]["id"]
        c.reopen(second)

        assert c.append_to_note(first, "transcript")
        assert c._find(c.document, first)["text"] == "existing\ntranscript"
        assert c._find(c.document, second)["text"] == ""
        assert not c.append_to_note(first, "   ")
        with pytest.raises(ValueError, match="identity"):
            c.append_to_note("missing", "no")
    finally:
        c.close(2)
        writer.close()


def test_archive_collision_and_unknown_target(tmp_path):
    store = NotesStore(tmp_path)
    writer = NotesWriter(store.save)
    clock = Clock()
    c = NotesController(store.load(), writer, clock.schedule, clock.cancel, lambda: clock.now / 1000)
    try:
        pinned = c.document["draft"]["id"]
        c.edit("archive")
        c.pin(pinned)
        draft = c.document["draft"]["id"]
        with pytest.raises(ValueError, match="draft"):
            c.unpin(pinned, protected_ids={draft})
        c.reopen(draft)
        c.edit("unsaved draft")
        before = c.document
        revision, jobs = c.revision, dict(clock.jobs)
        with pytest.raises(ValueError, match="draft"):
            c.unpin(pinned)
        with pytest.raises(ValueError, match="identity"):
            c.reopen("missing")
        with pytest.raises(ValueError, match="identity"):
            c.rename("missing", "ignored")
        assert c.document == before and c.revision == revision and clock.jobs == jobs
        assert c.close(3)
    finally:
        writer.close()


@pytest.mark.parametrize("failure_stage", ["before", "after"])
def test_archive_failed_transition_keeps_content(tmp_path, failure_stage):
    store = NotesStore(tmp_path)
    calls = []
    fail = [True]
    def save(doc):
        calls.append(doc)
        if fail[0] and (failure_stage == "before" or doc["archive"]):
            raise OSError("injected save failure")
        store.save(doc)
    writer = NotesWriter(save)
    clock = Clock()
    c = NotesController(store.load(), writer, clock.schedule, clock.cancel, lambda: clock.now / 1000)
    try:
        original = c.document["draft"]["id"]
        c.edit("retain this")
        from src.core.notes_controller import NotesTransitionError
        with pytest.raises(NotesTransitionError) as exc:
            c.pin(original)
        assert exc.value.stage == failure_stage
        assert c.dirty and not c.closed
        if failure_stage == "before":
            assert c.document["draft"]["id"] == original and not c.document["archive"]
            assert c.document["draft"]["text"] == "retain this"
        else:
            assert c.document["archive"][0]["id"] == original
            assert c.document["archive"][0]["text"] == "retain this"
            assert c.document["active_id"] == original
        fail[0] = False
        assert c.flush(3)
        if failure_stage == "before":
            assert c.pin(original)
        assert c.close(3)
        assert NotesStore(tmp_path).load() == c.document
    finally:
        writer.close()

@pytest.mark.parametrize("failure", [None, "content", "metadata"])
def test_unified_close_retry(tmp_path, failure):
    from src.core.notes_metadata import NotesMetadataStore
    content, meta = NotesStore(tmp_path), NotesMetadataStore(tmp_path)
    failures = [failure]
    def save_content(doc):
        if failures[0] == "content":
            raise OSError("content failure")
        content.save(doc)
    def save_meta(doc):
        if failures[0] == "metadata":
            raise OSError("metadata failure")
        meta.save(doc)
    writer = NotesWriter(save_content, metadata_save=save_meta)
    clock = Clock()
    try:
        c = NotesController(content.load(), writer, clock.schedule, clock.cancel,
                            lambda: clock.now / 1000, metadata=meta.load())
        c.edit("latest")
        c.update_metadata(x=-200, theme="light")
        assert c.close(2) == (failure is None)
        if failure:
            assert not c.closed
            assert c.dirty == (failure == "content")
            assert c.metadata_dirty == (failure == "metadata")
            failures[0] = None
            assert c.close(2)
        assert content.load()["draft"]["text"] == "latest"
        assert meta.load()["x"] == -200
        assert not clock.jobs
    finally:
        writer.close()


def test_metadata_debounce(tmp_path):
    from src.core.notes_metadata import NotesMetadataStore
    content, meta = NotesStore(tmp_path), NotesMetadataStore(tmp_path)
    writer = NotesWriter(content.save, metadata_save=meta.save)
    clock = Clock()
    try:
        c = NotesController(content.load(), writer, clock.schedule, clock.cancel,
                            lambda: clock.now / 1000, metadata=meta.load())
        assert c.update_metadata(x=-10)
        stale = next(iter(clock.jobs.values()))[1]
        clock.advance(2999)
        assert c.update_metadata(x=-20)
        stale()
        assert not c.update_metadata(x=-20)
        clock.advance(2999)
        assert not meta.path.exists()
        clock.advance(1)
        assert writer.metadata.wait(2, 2)
        assert not c.metadata_dirty
        assert meta.load()["x"] == -20
        assert not content.path.exists()
        assert c.close()
    finally:
        writer.close()
