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
    topology_generation: int | None = None
    topology_attempted_generation: int | None = None
    topology_failed_generation: int | None = None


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
        self._last_warning = ()
        self._warning_dirty = False
        self._warning_attempt_state = None
        self._warning_attempts = 0
        self._warning_inflight = None
        self._topology_warnings = ()
        self._warning_generation = None
        self._warning_batch = 0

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
        self._last_warning = ()
        self._warning_dirty = False
        self._warning_attempt_state = None
        self._warning_attempts = 0
        self._warning_inflight = None
        self._topology_warnings = ()
        self._warning_generation = None
        try:
            self._schedule()
        except Exception:
            self.stop()
            raise
        return True

    def register(self, key, callback, *, alive=lambda: True,
                 kind="main_enter", topology=None):
        self._assert_owner()
        if topology is None:
            _, sequence, _ = self.monitor.cursor()
            snapshot = None
        else:
            generation, sequence, valid, snapshot = self.monitor.snapshot()
            if not valid:
                snapshot = None
        sub = Subscription(sequence, callback, alive, kind, topology)
        self._subscriptions[key] = sub
        if snapshot is not None:
            event = Transition(generation, "topology", sequence, 0., snapshot)
            self._warning_batch += 1
            try:
                self._set_topology_warnings(event, self._epoch)
                self._deliver_topology(key, sub, event, self._epoch)
            finally:
                self._warning_batch -= 1
                self._publish_warnings()
        else:
            self._publish_warnings()

    def unregister(self, key):
        self._assert_owner()
        self._subscriptions.pop(key, None)
        self._publish_warnings()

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
            return True
        except Exception:
            log.exception("Corner bridge callback failed")
            return False

    def _live_current(self, key, sub, event, epoch):
        if self._subscriptions.get(key) is not sub or not self._current(event, epoch):
            return False
        try:
            alive = sub.alive()
        except Exception:
            log.exception("Corner subscriber liveness check failed")
            return False
        if self._subscriptions.get(key) is not sub:
            return False
        if not alive:
            self._subscriptions.pop(key, None)
            return False
        return self._current(event, epoch)

    def _deliver_topology(self, key, sub, event, epoch):
        if (sub.topology is None or sub.topology_attempted_generation == event.generation
                or not self._live_current(key, sub, event, epoch)
                or sub.topology_attempted_generation == event.generation):
            return
        # Prevent reentrant delivery without claiming success prematurely.
        sub.topology_attempted_generation = event.generation
        for _ in range(2):
            if not self._live_current(key, sub, event, epoch):
                return
            success = self._invoke(sub.topology, event)
            if not self._live_current(key, sub, event, epoch):
                return
            if success:
                sub.topology_generation = event.generation
                return
        sub.topology_failed_generation = event.generation

    def _set_topology_warnings(self, event, epoch):
        if not self._current(event, epoch, require_valid=event.kind != "error"):
            return
        warnings = tuple(event.topology.diagnostics) if event.topology else ()
        if event.diagnostic:
            warnings += (event.diagnostic,)
        self._topology_warnings = warnings
        self._warning_generation = event.generation

    def _effective_warnings(self):
        generation, _, valid = self.monitor.cursor()
        if self._warning_generation != generation:
            return None
        warnings = self._topology_warnings
        if valid and any(s.topology_failed_generation == generation
                         for s in self._subscriptions.values()):
            warnings += ("Window placement failed. Check Windows display settings.",)
        return tuple(dict.fromkeys(warnings))

    def _publish_warnings(self):
        if (not self._running or self._warning_batch or self.diagnostic is None
                or self._warning_inflight is not None):
            return
        # At most one delivery and one changed-state reconciliation per
        # legitimate publication. Further changes wait for the next dispatch.
        for _ in range(2):
            warnings = self._effective_warnings()
            if warnings is None:
                return
            if warnings != self._warning_attempt_state:
                self._warning_attempt_state = warnings
                self._warning_attempts = 0
            if ((warnings == self._last_warning and not self._warning_dirty)
                    or self._warning_attempts >= 2):
                return
            epoch = self._epoch
            token = object()
            self._warning_inflight = token
            self._warning_attempts += 1
            self._warning_dirty = True
            delivered = self._invoke(self.diagnostic, warnings)
            if self._warning_inflight is not token:
                return
            self._warning_inflight = None
            if not self._running or epoch != self._epoch:
                return
            if delivered:
                self._last_warning = warnings
                self._warning_dirty = False
            current = self._effective_warnings()
            if current is None or current == warnings:
                return

    def _dispatch(self, event, epoch):
        if not self._current(event, epoch, require_valid=event.kind != "error"):
            return
        self._warning_batch += 1
        try:
            if event.kind in ("topology", "resync", "error"):
                self._set_topology_warnings(event, epoch)
            self._dispatch_subscribers(event, epoch)
        finally:
            self._warning_batch -= 1
            self._publish_warnings()

    def _dispatch_subscribers(self, event, epoch):
        control = event.kind in ("topology", "resync")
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
                self._deliver_topology(key, sub, event, epoch)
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
        self._warning_inflight = None
        job, self._job = self._job, None
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:
                log.exception("Could not cancel corner drain")
        result = self.monitor.stop(timeout)
        self._stop_failed = not result
        return result
