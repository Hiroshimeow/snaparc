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
