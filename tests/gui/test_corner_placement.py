import pytest

from src.core.corner_monitor import Monitor, build_topology


@pytest.mark.parametrize("rect,expected", [
    ((-900, 100, -500, 300), (-900, 100, -500, 300)),
    ((-1300, 100, -900, 300), (-1000, 100, -600, 300)),
    ((100, -900, 500, -500), (100, -600, 500, -200)),
    ((-1500, 100, 500, 1100), (-1000, 0, 0, 560)),
])
def test_work_area_placement(rect, expected):
    from src.platform.corner_placement import fit_work_area
    areas = ((-1000, 0, 0, 560), (0, -600, 800, 0))
    assert fit_work_area(rect, areas) == expected


def test_actual_subscription_replays_clamp(monkeypatch):
    from types import SimpleNamespace
    from src.core.corner_monitor import CornerMonitor
    from src.gui.corner_bridge import CornerBridge
    from src.gui import FloatingWindow as fw
    monitor = CornerMonitor()
    root = SimpleNamespace()
    bridge = root._corner_bridge = CornerBridge(root, monitor)
    bridge._running = True
    top = monitor._reset(build_topology([Monitor((-1000,0,0,600),(-1000,0,0,560),(144,144))]), "topology")
    monitor.drain()
    window = fw.FloatingWindow.__new__(fw.FloatingWindow)
    window.master = SimpleNamespace(_root=lambda:root)
    window.win = SimpleNamespace(winfo_exists=lambda:True, bind=lambda *a,**kw:None)
    seen=[]
    def clamp(win, topology, current):
        assert window._corner_bridge is bridge and current()
        seen.append(topology)
    monkeypatch.setattr(fw, "clamp_native_window", clamp)
    window._subscribe_corner()
    assert seen == [top]
    window._unsubscribe_corner()
    bridge.stop()
