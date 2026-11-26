import threading
from types import SimpleNamespace
import pytest
from src.core.corner_monitor import Transition
from src.gui.corner_bridge import CornerBridge

class Root:
    def __init__(self):
        self.jobs = {}
        self.seq = 0
    def after(self, delay, fn):
        self.seq += 1
        self.jobs[self.seq] = fn
        return self.seq
    def after_cancel(self, token):
        self.jobs.pop(token, None)
    def tick(self):
        token = next(iter(self.jobs))
        self.jobs.pop(token)()

class Monitor:
    def __init__(self):
        self.g = 1
        self.seq = 0
        self.valid = True
        self.events = []
        self.starts = 0
        self.stop_ok = True
    def cursor(self):
        return self.g, self.seq, self.valid
    def start(self):
        self.starts += 1
        return True
    def stop(self, timeout=2):
        return self.stop_ok
    def drain(self):
        events, self.events = self.events, []
        return events
    def emit(self, kind):
        self.seq += 1
        self.events.append(Transition(self.g, kind, self.seq, 0))

@pytest.mark.parametrize("count", [0,1,5,6])
def test_one_timer_and_worker(count):
    root, monitor = Root(), Monitor()
    bridge = CornerBridge(root, monitor)
    seen = []
    assert bridge.start()
    assert not bridge.start()
    for i in range(count):
        bridge.register(i, lambda e, i=i: seen.append(i))
    monitor.emit("main_enter")
    root.tick()
    assert seen == list(range(count))
    assert len(root.jobs) == monitor.starts == 1
    assert bridge.stop()
    assert not root.jobs

def test_watermark_reentry_and_error():
    root, monitor = Root(), Monitor()
    bridge = CornerBridge(root, monitor)
    bridge.start()
    seen = []
    def first(event):
        seen.append("first")
        bridge.unregister("old")
        bridge.register("new", lambda e: seen.append("new"))
        raise ValueError("test")
    bridge.register("first", first)
    bridge.register("old", lambda e: seen.append("old"))
    monitor.emit("main_enter")
    bridge.register("late", lambda e: seen.append("late"))
    root.tick()
    assert seen == ["first"]
    bridge.unregister("first")
    monitor.emit("main_enter")
    root.tick()
    assert seen == ["first", "late", "new"] or seen == ["first", "new", "late"]
    bridge.stop()

def test_generation_change_and_stop_timeout():
    root, monitor = Root(), Monitor()
    bridge = CornerBridge(root, monitor)
    bridge.start()
    seen = []
    def first(event):
        seen.append(1)
        monitor.g += 1
    bridge.register(1, first)
    bridge.register(2, lambda e: seen.append(2))
    monitor.emit("topology")
    monitor.emit("main_enter")
    root.tick()
    assert seen == [1]
    monitor.stop_ok = False
    assert not bridge.stop()
    assert not bridge.start()
    assert not root.jobs

def test_owner_only():
    root, monitor = Root(), Monitor()
    bridge = CornerBridge(root, monitor)
    errors = []
    def worker():
        try:
            bridge.start()
        except RuntimeError:
            errors.append(True)
    th = threading.Thread(target=worker)
    th.start()
    th.join()
    assert errors == [True]
    assert not root.jobs
