"""Owner-thread bridge for the single application corner monitor."""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Callable

from src.core.corner_monitor import CornerMonitor, Transition

log = logging.getLogger(__name__)


@dataclass(eq=False)
class Subscription:
    watermark: int
    callback: Callable[[Transition], None]
    alive: Callable[[], bool]
    kind: str
    topology: Callable[[Transition], None] | None


class CornerBridge:
    """Only the owner may register, drain or schedule Tk callbacks.

    The monitor owns the reader; this object owns exactly one after job.
    A stopped bridge discards its subscriptions. A timed-out reader cannot
    be replaced through this bridge.
    """

    def __init__(self, root, monitor=None, *, interval_ms=50, diagnostic=None):
        self.root = root
        self.monitor = monitor if monitor is not None else CornerMonitor()
        self.interval_ms = interval_ms
        self.diagnostic = diagnostic
        self._owner = threading.get_ident()
        self._subscriptions = {}
        self._job = None
        self._running = False
        self._stop_failed = False
        self._epoch = 0
        self._last_warning = None

    def _assert_owner(self):
        if threading.get_ident() != self._owner:
            raise RuntimeError("Corner bridge requires the UI owner thread")

    def start(self):
        self._assert_owner()
        if self._running or self._stop_failed:
            return False
        if not self.monitor.start():
            return False
        self._epoch += 1
        self._running = True
        self._last_warning = None
        try:
            self._schedule()
        except Exception:
            self.stop()
            raise
        return True

    def register(self, key, callback, *, alive=lambda: True,
                 kind="main_enter", topology=None):
        self._assert_owner()
        _, sequence, _ = self.monitor.cursor()
        self._subscriptions[key] = Subscription(sequence, callback, alive, kind, topology)

    def unregister(self, key):
        self._assert_owner()
        self._subscriptions.pop(key, None)

    def _schedule(self):
        epoch = self._epoch
        self._job = self.root.after(self.interval_ms, lambda: self._drain(epoch))

    def _current(self, event, epoch, require_valid=True):
        if not self._running or epoch != self._epoch:
            return False
        generation, _, valid = self.monitor.cursor()
        return generation == event.generation and (valid or not require_valid)

    def _invoke(self, callback, event):
        try:
            callback(event)
        except Exception:
            log.exception("Corner bridge callback failed")

    def _dispatch(self, event, epoch):
        control = event.kind in ("topology", "resync")
        if not self._current(event, epoch, require_valid=event.kind != "error"):
            return
        if self.diagnostic is not None:
            warnings = tuple(event.topology.diagnostics) if control and event.topology else ()
            if event.diagnostic:
                warnings += (event.diagnostic,)
            if (control or event.kind == "error") and warnings != self._last_warning:
                self._last_warning = warnings
                if warnings:
                    self._invoke(self.diagnostic, warnings)
        for key, sub in tuple(self._subscriptions.items()):
            if not self._current(event, epoch):
                break
            if self._subscriptions.get(key) is not sub:
                continue
            try:
                alive = sub.alive()
            except Exception:
                log.exception("Corner subscriber liveness check failed")
                continue
            if not alive:
                if self._subscriptions.get(key) is sub:
                    self._subscriptions.pop(key, None)
                continue
            if self._subscriptions.get(key) is not sub or not self._current(event, epoch):
                continue
            if control and event.topology is not None and sub.topology is not None:
                self._invoke(sub.topology, event)
            elif event.kind == sub.kind and event.sequence > sub.watermark:
                self._invoke(sub.callback, event)

    def _drain(self, epoch):
        self._assert_owner()
        if not self._running or epoch != self._epoch:
            return
        self._job = None
        try:
            for event in self.monitor.drain():
                self._dispatch(event, epoch)
        finally:
            if self._running and epoch == self._epoch:
                try:
                    self._schedule()
                except Exception:
                    log.exception("Corner drain scheduling failed; stopping reader")
                    self.stop()

    def stop(self, timeout=2.0):
        self._assert_owner()
        self._running = False
        self._epoch += 1
        self._subscriptions.clear()
        job, self._job = self._job, None
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:
                log.exception("Could not cancel corner drain")
        result = self.monitor.stop(timeout)
        self._stop_failed = not result
        return result
