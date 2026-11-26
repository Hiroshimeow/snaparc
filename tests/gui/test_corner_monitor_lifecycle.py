# Promoted from independently verified synthetic/native read-only probes.
import ctypes
import sys
import threading
import time
import pytest
from src.core import corner_monitor as cm

def m(r): return cm.Monitor(r,r)
def wait(pred):
    end=time.monotonic()+2
    while not pred() and time.monotonic()<end: time.sleep(.005)
    assert pred()
class Reader:
    point=(50,50)
    layout=(m((0,0,100,100)),)
    def position(self): return self.point
    def monitors(self): return self.layout
def test_invalid_control_event_has_no_stale_topology():
    s=cm.CornerMonitor()
    s._reset(cm.build_topology([m((0,0,100,100))]),"topology")
    s.drain()
    s._reset(None,"error","synthetic")
    e,=s.drain()
    assert not s.cursor()[2]
    assert e.topology is None, (e.generation,e.topology.generation)
def test_stop_timeout_invalidates_pending_entries():
    r=Reader(); entered=threading.Event(); release=threading.Event()
    class Blocking(Reader):
        block=False
        def position(self):
            if self.block:
                entered.set(); assert release.wait(3)
            return self.point
    r=Blocking(); s=cm.CornerMonitor(lambda:r,interval=.01)
    try:
        s.start(); wait(lambda:s.cursor()[2]); s.drain()
        r.point=(1,1); wait(lambda:s.cursor()[1]>=3)
        r.block=True; assert entered.wait(2)
        assert not s.stop(.01)
        assert not s.cursor()[2], "stop requested but subscription remains valid"
        assert not any(e.kind.endswith("_enter") for e in s.drain())
    finally:
        release.set(); assert s.stop()
def test_topology_replacement_discards_pending_and_latches():
    r=Reader(); s=cm.CornerMonitor(lambda:r,interval=.01,refresh=.02)
    try:
        s.start(); wait(lambda:s.cursor()[2]); g,seq,_=s.cursor()
        r.point=(1,1); wait(lambda:s.cursor()[1]>seq)
        r.layout=(m((0,0,120,120)),)
        wait(lambda:s.cursor()[0]>g)
        assert [e.kind for e in s.drain()]==["topology"]
        seq=s.cursor()[1]; time.sleep(.05); assert s.cursor()[1]==seq
        r.point=(50,50); wait(lambda:s.cursor()[1]>seq)
        assert [e.kind for e in s.drain()]==["main_exit"]
        r.point=(1,1); wait(lambda:s.cursor()[1]>seq+1)
        assert [e.kind for e in s.drain()]==["main_enter"]
    finally: assert s.stop()
@pytest.mark.skipif(sys.platform != "win32", reason="Win32 native read-only probe")
def test_native_read_only_abi():
    n=cm.NativeCursor()
    assert ctypes.sizeof(cm.wintypes.POINT)==8
    assert ctypes.sizeof(cm.wintypes.LPARAM)==ctypes.sizeof(ctypes.c_void_p)
    point=n.position(); monitors=n.monitors()
    print("native ABI",ctypes.sizeof(cm.wintypes.LPARAM),"monitors",len(monitors),"rects",[m.rect for m in monitors])
    assert len(point)==2 and all(isinstance(x,int) for x in point)
    assert monitors and all(cm.valid_rect(m.rect) for m in monitors)
def test_pointwise_overlap_and_full_union_exit():
    t = cm.build_topology([m((0,0,15,15))],1)
    assert any("overlap" in x for x in t.diagnostics)
    assert t.note_reachable
    d = cm.EdgeDetector()
    assert d.sample(t,(14,0)) == ()
    assert d.sample(t,(7,7)) == ()
    assert d.sample(t,(14,14)) == ()
    assert d.sample(t,(0,0)) == ()
    assert d.sample(t,(14,0)) == ()
    assert d.sample(t,(14,14)) == ("note_enter",)
    assert d.sample(t,(14,0)) == ("note_exit",)
    assert d.sample(t,(0,0)) == ("main_enter",)

def test_fully_overlapping_unreachable_notes_warn_and_suppress():
    t = cm.build_topology([m((0,0,5,5))],1)
    assert not t.note_reachable
    assert any("unreachable" in x for x in t.diagnostics)
    assert any("overlap" in x for x in t.diagnostics)
    d = cm.EdgeDetector()
    assert d.sample(t,(20,20)) == ()
    assert d.sample(t,(1,1)) == ()
    assert d.sample(t,(20,20)) == ()
    assert d.sample(t,(1,1)) == ()

@pytest.mark.skipif(sys.platform != "win32", reason="Win32 native read-only probe")
def test_native_default_worker_read_only():
    s=cm.CornerMonitor()
    try:
        assert s.start(); wait(lambda:s.cursor()[2])
        assert [e.kind for e in s.drain()]==["topology"]
    finally: assert s.stop()
