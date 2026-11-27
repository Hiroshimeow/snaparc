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

@pytest.mark.parametrize("after,read_ok,stale,expected_error", [
    ((-1300,100,-900,300), True, False, True),
    ((-990,100,-590,300), True, False, False),
    ((0,0,0,0), True, False, True),
    ((-990,100,-590,300), False, False, True),
    ((-1300,100,-900,300), True, True, False),
])
def test_native_post_move_containment(monkeypatch, after, read_ok, stale, expected_error):
    from types import SimpleNamespace
    from src.platform import corner_placement as cp
    reads, moves, contexts = [], [], []
    def get_rect(hwnd, ptr):
        reads.append(hwnd)
        values = (-1300,100,-900,300) if len(reads) == 1 else after
        ptr._obj.left, ptr._obj.top, ptr._obj.right, ptr._obj.bottom = values
        return len(reads) == 1 or read_ok
    def move(*args):
        moves.append(args)
        return True
    def context(value):
        contexts.append(value)
        return 123
    # Python functions support ctypes signature attributes.
    api = SimpleNamespace(GetAncestor=lambda *a: 42, GetWindowRect=get_rect,
                          SetWindowPos=move, SetThreadDpiAwarenessContext=context)
    monkeypatch.setattr(cp.ctypes, "WinDLL", lambda *a, **kw: api)
    top = build_topology([Monitor((-1000,0,0,600),(-1000,0,0,560))])
    win = SimpleNamespace(winfo_id=lambda: 7)
    current = lambda: not (stale and moves)
    if expected_error:
        with pytest.raises((OSError, ValueError)):
            cp.clamp_native_window(win, top, current)
    else:
        cp.clamp_native_window(win, top, current)
    assert moves == [(42,None,-1000,100,400,200,0x0014)]
    assert contexts[-1] == 123
    if not stale:
        assert reads == [42,42]
