"""Cap regression uses the real non-reentrant registry lock in a bounded child."""
import subprocess
import sys
import textwrap

import pytest

from src.gui import FloatingWindow as fw
from src.utils.DataPacket import DataPacket


class Root:
    pass


class Handle:
    def __init__(self):
        self.alive = True
    def winfo_exists(self):
        return self.alive


class FakeWindow:
    def __init__(self, idx, *, fail=None):
        self.idx = idx
        self.win = Handle()
        self.fail = fail
    def close(self):
        if self.fail == "before":
            raise RuntimeError("close failed before destroy")
        self.win.alive = False
        with fw.FLOAT_WINDOW_LIST_LOCK:
            if self in fw.FLOAT_WINDOW_LIST:
                fw.FLOAT_WINDOW_LIST.remove(self)
        if self.fail == "after":
            raise RuntimeError("close failed after destroy")
    def update_ans(self, packet):
        if self.fail:
            raise RuntimeError("reuse failure")


@pytest.fixture
def registry(monkeypatch):
    windows = []
    monkeypatch.setattr(fw, "FLOAT_WINDOW_LIST", windows)
    monkeypatch.setattr(fw.tk, "Tk", Root)
    def create(root, packet):
        windows.append(FakeWindow(packet.ans))
    monkeypatch.setattr(fw, "FloatingWindow", create)
    return windows


def test_real_lock_eviction_bounded_subprocess():
    code = textwrap.dedent("""
        from src.gui import FloatingWindow as fw
        from src.utils.DataPacket import DataPacket
        class Root: pass
        fw.tk.Tk = Root
        evicted = []
        class Fake:
            def __init__(self, root, packet):
                self.win = self
                self.idx = packet.ans
                self.alive = True
                fw.FLOAT_WINDOW_LIST.append(self)
            def winfo_exists(self): return self.alive
            def close(self):
                evicted.append(self.idx)
                self.alive = False
                with fw.FLOAT_WINDOW_LIST_LOCK:
                    if self in fw.FLOAT_WINDOW_LIST:
                        fw.FLOAT_WINDOW_LIST.remove(self)
        fw.FloatingWindow = Fake
        for i in range(9):
            fw.show_floating_window(Root(), DataPacket(ans=i, create_new=True))
        assert evicted == [0, 1, 2], evicted
        assert [w.idx for w in fw.FLOAT_WINDOW_LIST] == list(range(3, 9))
    """)
    result = subprocess.run([sys.executable, "-c", code], capture_output=True,
                            text=True, timeout=6)
    assert result.returncode == 0, result.stdout + result.stderr


def test_close_failure_preserves_live_cap(registry):
    registry.extend(FakeWindow(i, fail="before" if i == 0 else None) for i in range(6))
    fw.show_floating_window(Root(), DataPacket(ans=6, create_new=True))
    assert [w.idx for w in registry] == list(range(6))


def test_close_after_destroy_allows_replacement(registry):
    registry.extend(FakeWindow(i, fail="after" if i == 0 else None) for i in range(6))
    fw.show_floating_window(Root(), DataPacket(ans=6, create_new=True))
    assert [w.idx for w in registry] == list(range(1, 7))


def test_reuse_failure_keeps_live_window_tracked(registry):
    registry.extend(FakeWindow(i, fail="before" if i == 5 else None) for i in range(6))
    fw.show_floating_window(Root(), DataPacket(ans=6, create_new=False))
    assert len(registry) == 6
    assert registry[-1].idx == 6
    assert any(w.idx == 5 for w in registry)


def test_dead_entry_pruned(registry):
    registry.append(FakeWindow(0))
    registry[0].win.alive = False
    fw.show_floating_window(Root(), DataPacket(ans=1))
    assert [w.idx for w in registry] == [1]


def test_reentrant_creation_serialized(registry, monkeypatch):
    registry.extend(FakeWindow(i) for i in range(5))
    def create(root, packet):
        if packet.ans == "outer":
            fw.show_floating_window(root, DataPacket(ans="nested", create_new=True))
        registry.append(FakeWindow(packet.ans))
    monkeypatch.setattr(fw, "FloatingWindow", create)
    fw.show_floating_window(Root(), DataPacket(ans="outer", create_new=True))
    assert [w.idx for w in registry] == [1, 2, 3, 4, "outer", "nested"]


def test_guard_retains_failed_live_victim(registry):
    from src.core.memory_guard import MemoryGuard
    registry.extend(FakeWindow(i, fail="before" if i == 0 else None) for i in range(7))
    stats = MemoryGuard().enforce_window_cap(registry)
    assert registry[0].idx == 0
    assert stats == {"active_windows": 7, "closed_windows": 0}


def test_guard_counts_destroyed_even_when_close_raises(registry):
    from src.core.memory_guard import MemoryGuard
    registry.extend(FakeWindow(i, fail="after" if i == 0 else None) for i in range(7))
    assert MemoryGuard().enforce_window_cap(registry) == {"active_windows": 6, "closed_windows": 1}
    assert [w.idx for w in registry] == list(range(1, 7))

def test_failed_outer_drain_processes_nested_once(monkeypatch, capsys):
    class StubRoot:
        def winfo_exists(self):
            return True

    root = StubRoot()
    seen = []
    def one(root, packet):
        seen.append(packet.ans)
        if packet.ans == "outer":
            fw.show_floating_window(root, DataPacket(ans="nested", create_new=True))
            raise RuntimeError("synthetic outer failure")

    monkeypatch.setattr(fw.tk, "Tk", StubRoot)
    monkeypatch.setattr(fw, "_show_one_window", one)
    monkeypatch.setattr(fw, "_pending_window_requests", __import__("collections").deque())
    monkeypatch.setattr(fw, "_window_request_active", False)
    with pytest.raises(RuntimeError, match="synthetic outer failure"):
        fw.show_floating_window(root, DataPacket(ans="outer", create_new=True))
    assert seen == ["outer", "nested"]
    assert not fw._pending_window_requests
    assert not fw._window_request_active
    assert "synthetic outer failure" in capsys.readouterr().out
    fw.show_floating_window(root, DataPacket(ans="unrelated", create_new=True))
    assert seen == ["outer", "nested", "unrelated"]


def test_destroyed_real_root_rejected_without_replay(monkeypatch):
    dead = fw.tk.Tk()
    dead.withdraw()
    dead.destroy()
    seen = []
    monkeypatch.setattr(fw, "_show_one_window", lambda root, packet: seen.append(packet.ans))
    monkeypatch.setattr(fw, "_pending_window_requests", __import__("collections").deque())
    monkeypatch.setattr(fw, "_window_request_active", False)
    with pytest.raises(RuntimeError, match="root is no longer live"):
        fw.show_floating_window(dead, DataPacket(ans="dead", create_new=True))
    assert not seen
    assert not fw._pending_window_requests
    assert not fw._window_request_active
    live = fw.tk.Tk()
    live.withdraw()
    try:
        fw.show_floating_window(live, DataPacket(ans="live", create_new=True))
        assert seen == ["live"]
    finally:
        live.destroy()
