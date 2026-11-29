"""Owner-thread Tk dispatcher for Notes background completions."""
from __future__ import annotations

from collections import deque
import threading


class NotesUiDispatcher:
    def __init__(self, root, *, interval_ms=20, batch_limit=64):
        self.root = root
        self.interval_ms = int(interval_ms)
        self.batch_limit = int(batch_limit)
        self._owner = threading.get_ident()
        self._lock = threading.Lock()
        self._queue = deque()
        self._closed = False
        self._job = self.root.after(self.interval_ms, self._drain)

    def _assert_owner(self):
        if threading.get_ident() != self._owner:
            raise RuntimeError("Notes UI dispatcher requires owner thread")

    def submit(self, callback):
        with self._lock:
            if self._closed:
                return False
            self._queue.append(callback)
            return True

    def _drain(self):
        self._assert_owner()
        with self._lock:
            self._job = None
            if self._closed:
                self._queue.clear()
                return
            callbacks = []
            while self._queue and len(callbacks) < self.batch_limit:
                callbacks.append(self._queue.popleft())
        for callback in callbacks:
            try:
                callback()
            except Exception:
                # Individual completion failures are owned by the callback;
                # one bad callback must not stop the Notes UI pump.
                pass
        with self._lock:
            if self._closed:
                self._queue.clear()
                return
            self._job = self.root.after(self.interval_ms, self._drain)

    def close(self):
        self._assert_owner()
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._queue.clear()
            job, self._job = self._job, None
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
