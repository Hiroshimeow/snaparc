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
    def snapshot(self):
        return (*self.cursor(), None)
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

@pytest.mark.parametrize("stop_ok", [True, False])
def test_reschedule_failure_stops_reader(stop_ok):
    class FailingRoot(Root):
        def after(self, delay, fn):
            if self.seq:
                raise RuntimeError("synthetic after failure")
            return super().after(delay, fn)

    class CountingMonitor(Monitor):
        def __init__(self):
            super().__init__()
            self.stops = 0
            self.stop_ok = stop_ok

        def stop(self, timeout=2):
            self.stops += 1
            return super().stop(timeout)

    root, monitor = FailingRoot(), CountingMonitor()
    bridge = CornerBridge(root, monitor)
    seen = []
    assert bridge.start()
    bridge.register("old", lambda event: seen.append(event))
    stale = next(iter(root.jobs.values()))
    root.tick()
    assert monitor.stops == 1
    assert not bridge._running
    assert bridge._job is None and not root.jobs
    assert not bridge._subscriptions
    monitor.emit("main_enter")
    stale()
    assert not seen
    assert monitor.stops == 1
    if not stop_ok:
        assert not bridge.start()
        assert monitor.starts == 1

@pytest.mark.parametrize("count", [0, 1, 5, 6])
def test_floating_windows_share_root_bridge(count):
    from src.gui.FloatingWindow import FloatingWindow

    root, monitor = Root(), Monitor()
    bridge = root._corner_bridge = CornerBridge(root, monitor)
    assert bridge.start()
    monitor.emit("main_enter")
    windows, seen = [], []
    for i in range(count):
        window = FloatingWindow.__new__(FloatingWindow)
        window.master = SimpleNamespace(_root=lambda: root)
        window.win = SimpleNamespace(winfo_exists=lambda: True, bind=lambda *a, **kw: None)
        window.toggle_visibility = lambda i=i: seen.append(i)
        window._subscribe_corner()
        windows.append(window)
    root.tick()
    assert not seen  # pre-registration event is stale
    monitor.emit("main_enter")
    root.tick()
    assert seen == list(range(count))
    assert monitor.starts == len(root.jobs) == 1
    for window in windows:
        window._unsubscribe_corner()
    monitor.emit("main_enter")
    root.tick()
    assert seen == list(range(count))
    assert bridge.stop()
    assert not root.jobs


def test_no_legacy_floating_reader():
    from src.gui.FloatingWindow import FloatingWindow
    assert not hasattr(FloatingWindow, "check_global_mouse_position")


def test_root_lifecycle_owns_corner_bridge():
    import ast
    from pathlib import Path
    source = ast.parse(Path("main.py").read_text(encoding="utf-8"))
    app = next(n for n in source.body if isinstance(n, ast.ClassDef)
               and n.name == "ScreenshotApp")
    methods = {n.name: n for n in app.body if isinstance(n, ast.FunctionDef)}
    init, run, shutdown = (ast.unparse(methods[k]) for k in ("__init__", "run", "on_exit"))
    assert "self.root._corner_bridge = CornerBridge(self.root" in init
    assert run.index(".start()") < run.index("self.root.mainloop()")
    assert shutdown.index("bridge.stop()") < shutdown.index("self.root.destroy()")

@pytest.fixture
def real_corner_window(monkeypatch):
    import tkinter as tk
    from src.gui import FloatingWindow as fw
    root = tk.Tk()
    root.withdraw()
    master = tk.Toplevel(root)
    master.withdraw()
    bridge = root._corner_bridge = CornerBridge(root, Monitor())
    window = fw.FloatingWindow.__new__(fw.FloatingWindow)
    window.master = master
    window.win = tk.Toplevel(master)
    window.win.withdraw()
    window._cancel_timer_loop = lambda: None
    monkeypatch.setattr(fw, "FLOAT_WINDOW_LIST", [window])
    try:
        yield window, bridge
    finally:
        # The fixture owns this backlink; stop successfully before detaching it.
        monkeypatch.undo()
        assert bridge.stop()
        assert root.__dict__.get("_corner_bridge") is bridge
        del root._corner_bridge
        root.destroy()
        assert "_corner_bridge" not in root.__dict__
        assert "destroy" not in window.win.__dict__
        assert "register" not in bridge.__dict__


def test_external_destroy_without_transition(real_corner_window):
    import tkinter as tk
    window, bridge = real_corner_window
    window._subscribe_corner()
    child = tk.Label(window.win)
    child.destroy()
    assert window in bridge._subscriptions
    window.win.destroy()
    assert window not in bridge._subscriptions


def test_partial_registration_failure_rollback(real_corner_window, monkeypatch):
    window, bridge = real_corner_window
    register = bridge.register
    def partial(*args, **kwargs):
        register(*args, **kwargs)
        raise RuntimeError("partial registration")
    monkeypatch.setitem(bridge.__dict__, "register", partial)
    with pytest.raises(RuntimeError, match="partial registration"):
        window._subscribe_corner()
    window._rollback_initialization()
    assert window not in bridge._subscriptions


def test_retained_rollback_has_subscription(real_corner_window, monkeypatch):
    window, bridge = real_corner_window
    destroy = window.win.destroy
    def fail():
        raise RuntimeError("before destroy")
    monkeypatch.setitem(window.win.__dict__, "destroy", fail)
    window._rollback_initialization()
    assert window in bridge._subscriptions
    monkeypatch.delitem(window.win.__dict__, "destroy")
    destroy()
    assert window not in bridge._subscriptions

def test_latest_topology_replay():
    from src.core.corner_monitor import CornerMonitor, Monitor as Display, build_topology
    monitor = CornerMonitor()
    root = Root()
    bridge = CornerBridge(root, monitor)
    bridge._running = True
    topology = build_topology([Display((0,0,800,600),(0,0,800,560))])
    published = monitor._reset(topology, "topology")
    monitor.drain()
    seen = []
    bridge.register("late", lambda e: pytest.fail("synthetic entry"),
                    topology=lambda e: seen.append(e.topology))
    assert seen == [published]
    g, seq, valid, snapshot = monitor.snapshot()
    assert valid and snapshot is published and snapshot.generation == g
    bridge._dispatch(Transition(g, "topology", seq, 0, snapshot), bridge._epoch)
    assert seen == [published]
    invalid = monitor._reset(None, "error")
    assert invalid is None and monitor.snapshot()[2:] == (False, None)
    bridge.register("invalid", lambda e: pytest.fail("synthetic entry"),
                    topology=lambda e: seen.append(e.topology))
    assert seen == [published]
    next_topology = monitor._reset(topology, "topology")
    for event in monitor.drain():
        bridge._dispatch(event, bridge._epoch)
    assert seen == [published, next_topology, next_topology]


def test_topology_replay_reentrant_stop():
    from src.core.corner_monitor import CornerMonitor, Monitor as Display, build_topology
    root, monitor = Root(), CornerMonitor()
    bridge = CornerBridge(root, monitor)
    bridge._running = True
    monitor._reset(build_topology([Display((0,0,800,600),(0,0,800,560))]), "topology")
    seen = []
    def replay(event):
        seen.append(event.generation)
        bridge.unregister("outer")
        bridge.stop()
    bridge.register("outer", lambda e: None, topology=replay)
    assert len(seen) == 1 and not bridge._subscriptions and not bridge._running

def test_topology_retry_and_success_watermark():
    from src.core.corner_monitor import CornerMonitor, Monitor as Display, build_topology
    monitor = CornerMonitor()
    bridge = CornerBridge(Root(), monitor)
    bridge._running = True
    layout = build_topology([Display((0,0,800,600),(0,0,800,560))])
    top = monitor._reset(layout, "topology")
    monitor.drain()
    attempts = []
    def callback(event):
        assert bridge._subscriptions["w"].topology_generation is None
        attempts.append(event.generation)
        if len(attempts) == 1:
            raise OSError("transient placement")
    bridge.register("w", lambda e: pytest.fail("synthetic entry"), topology=callback)
    assert attempts == [top.generation, top.generation]
    assert bridge._subscriptions["w"].topology_generation == top.generation
    bridge._dispatch(Transition(top.generation, "topology", 1, 0, top), bridge._epoch)
    assert len(attempts) == 2


def test_topology_persistent_failure_bounded():
    from src.core.corner_monitor import CornerMonitor, Monitor as Display, build_topology
    monitor = CornerMonitor()
    bridge = CornerBridge(Root(), monitor)
    bridge._running = True
    layout = build_topology([Display((0,0,800,600),(0,0,800,560))])
    top = monitor._reset(layout, "topology")
    monitor.drain()
    attempts = []
    def callback(event):
        attempts.append(event.generation)
        raise OSError("persistent placement")
    bridge.register("w", lambda e: pytest.fail("synthetic entry"), topology=callback)
    bridge._dispatch(Transition(top.generation, "topology", 1, 0, top), bridge._epoch)
    assert attempts == [top.generation, top.generation]
    assert bridge._subscriptions["w"].topology_generation is None
    newer = monitor._reset(layout, "topology")
    for event in monitor.drain():
        bridge._dispatch(event, bridge._epoch)
    assert attempts == [top.generation]*2 + [newer.generation]*2

def test_topology_liveness_reentry_does_not_redeliver():
    from src.core.corner_monitor import CornerMonitor, Monitor as Display, build_topology
    monitor = CornerMonitor()
    bridge = CornerBridge(Root(), monitor)
    bridge._running = True
    top = monitor._reset(build_topology([Display((0,0,800,600),(0,0,800,560))]), "topology")
    monitor.drain()
    event = Transition(top.generation, "topology", 1, 0, top)
    entered = []
    delivered = []
    def alive():
        if not entered:
            entered.append(True)
            bridge._dispatch(event, bridge._epoch)
        return True
    bridge.register("w", lambda e: pytest.fail("synthetic entry"),
                    alive=alive, topology=lambda e: delivered.append(e.generation))
    assert delivered == [top.generation]

def test_placement_diagnostic_aggregate_and_rearm():
    from src.core.corner_monitor import CornerMonitor, Monitor as Display, build_topology
    monitor = CornerMonitor()
    warnings = []
    bridge = CornerBridge(Root(), monitor, diagnostic=warnings.append)
    bridge._running = True
    layout = build_topology([Display((0,0,800,600),(0,0,800,560))])
    monitor._reset(layout, "topology")
    monitor.drain()
    attempts = []
    def fail(event):
        attempts.append(event.generation)
        raise OSError("placement")
    for key in ("a", "b"):
        bridge.register(key, lambda e: pytest.fail("synthetic entry"), topology=fail)
    assert len(attempts) == 4
    assert all(s.topology_generation is None for s in bridge._subscriptions.values())
    assert len(warnings) == 1 and warnings[0]
    bridge.unregister("a")
    assert len(warnings) == 1
    bridge.unregister("b")
    assert warnings[-1] == () and len(warnings) == 2
    bridge.register("c", lambda e: pytest.fail("synthetic entry"), topology=fail)
    assert warnings == [warnings[0], (), warnings[0]]


def test_placement_diagnostic_persistent_new_generation():
    from src.core.corner_monitor import CornerMonitor, Monitor as Display, build_topology
    monitor = CornerMonitor()
    warnings = []
    bridge = CornerBridge(Root(), monitor, diagnostic=warnings.append)
    bridge._running = True
    layout = build_topology([Display((0,0,800,600),(0,0,800,560))])
    monitor._reset(layout, "topology")
    monitor.drain()
    state = [True]
    def callback(event):
        if state[0]:
            raise OSError("placement")
    for key in ("a", "b"):
        bridge.register(key, lambda e: pytest.fail("synthetic entry"), topology=callback)
    assert len(warnings) == 1
    monitor._reset(layout, "topology")
    for event in monitor.drain():
        bridge._dispatch(event, bridge._epoch)
    assert len(warnings) == 1
    state[0] = False
    monitor._reset(layout, "topology")
    for event in monitor.drain():
        bridge._dispatch(event, bridge._epoch)
    assert len(warnings) == 2 and warnings[-1] == ()

def test_diagnostic_failure_retries_on_legitimate_dispatch():
    from src.core.corner_monitor import CornerMonitor, Monitor as Display, build_topology
    monitor = CornerMonitor()
    seen = []
    def notify(warnings):
        seen.append(warnings)
        if len(seen) == 1:
            raise OSError("surface unavailable")
    bridge = CornerBridge(Root(), monitor, diagnostic=notify)
    bridge._running = True
    top = monitor._reset(build_topology([Display((0,0,800,600),(0,0,800,560))]), "topology")
    monitor.drain()
    def fail(event):
        raise OSError("placement")
    bridge.register("w", lambda e: pytest.fail("synthetic entry"), topology=fail)
    assert len(seen) == 1
    event = Transition(top.generation, "topology", 1, 0, top)
    bridge._dispatch(event, bridge._epoch)
    assert len(seen) == 2 and seen[0] == seen[1]
    bridge._dispatch(event, bridge._epoch)
    assert len(seen) == 2
    bridge.unregister("w")
    assert seen[-1] == ()

def test_diagnostic_persistent_failure_budget_and_rearm():
    from src.core.corner_monitor import CornerMonitor, Monitor as Display, build_topology
    monitor = CornerMonitor()
    seen = []
    def notify(warnings):
        seen.append(warnings)
        raise OSError("surface unavailable")
    bridge = CornerBridge(Root(), monitor, diagnostic=notify)
    bridge._running = True
    top = monitor._reset(build_topology([Display((0,0,800,600),(0,0,800,560))]), "topology")
    monitor.drain()
    def fail(event):
        raise OSError("placement")
    bridge.register("w", lambda e: None, topology=fail)
    event = Transition(top.generation, "topology", 1, 0, top)
    for _ in range(5):
        bridge._dispatch(event, bridge._epoch)
    assert len(seen) == 2
    bridge.unregister("w")
    assert seen[-1] == ()  # even failed delivery may have changed the surface
    bridge.register("new", lambda e: None, topology=fail)
    assert len(seen) == 4 and seen[-1] == seen[0]


def test_diagnostic_reentrant_recovery():
    from src.core.corner_monitor import CornerMonitor, Monitor as Display, build_topology
    monitor = CornerMonitor()
    seen = []
    def notify(warnings):
        seen.append(warnings)
        if warnings:
            bridge.unregister("w")
    bridge = CornerBridge(Root(), monitor, diagnostic=notify)
    bridge._running = True
    monitor._reset(build_topology([Display((0,0,800,600),(0,0,800,560))]), "topology")
    monitor.drain()
    def fail(event):
        raise OSError("placement")
    bridge.register("w", lambda e: None, topology=fail)
    assert len(seen) == 2 and seen[0] and seen[1] == ()
    assert bridge._last_warning == ()

def test_diagnostic_partial_delivery_requires_recovery():
    from src.core.corner_monitor import CornerMonitor, Monitor as Display, build_topology
    monitor = CornerMonitor()
    seen = []
    def notify(warnings):
        seen.append(warnings)
        if warnings:
            raise OSError("partial delivery")
    bridge = CornerBridge(Root(), monitor, diagnostic=notify)
    bridge._running = True
    monitor._reset(build_topology([Display((0,0,800,600),(0,0,800,560))]), "topology")
    monitor.drain()
    def fail(event):
        raise OSError("placement")
    bridge.register("w", lambda e: None, topology=fail)
    bridge.unregister("w")
    assert len(seen) == 2 and seen[-1] == ()


def test_diagnostic_alternating_reentry_is_bounded():
    from src.core.corner_monitor import CornerMonitor, Monitor as Display, build_topology
    monitor = CornerMonitor()
    seen = []
    alternating = [True]
    def fail(event):
        raise OSError("placement")
    def notify(warnings):
        seen.append(warnings)
        if alternating[0] and len(seen) < 20:
            if warnings:
                bridge.unregister("w")
            else:
                bridge.register("w", lambda e: None, topology=fail)
    bridge = CornerBridge(Root(), monitor, diagnostic=notify)
    bridge._running = True
    top = monitor._reset(build_topology([Display((0,0,800,600),(0,0,800,560))]), "topology")
    monitor.drain()
    bridge.register("w", lambda e: None, topology=fail)
    assert len(seen) <= 2
    alternating[0] = False
    bridge._dispatch(Transition(top.generation, "topology", 1, 0, top), bridge._epoch)
    assert seen[-1] == bridge._effective_warnings()
