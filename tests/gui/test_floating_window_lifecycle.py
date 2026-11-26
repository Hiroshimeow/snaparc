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
