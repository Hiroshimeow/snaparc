# Promoted from independently verified synthetic/native read-only probes.
import ctypes
import sys
import threading
import time
import pytest
from src.core import corner_monitor as cm

def m(rect,dpi=(96,96),work=None):
    return cm.Monitor(rect,work or rect,dpi)

def test_priority_half_open_negative():
    t=cm.build_topology([m((-100,0,0,100)),m((0,0,100,100))],1)
    assert t.main_zones == ((-100,0,-90,10),(90,0,100,10))
    assert t.note_zone == (90,90,100,100)
    assert cm.contains(t.main_zones[0],(-91,9))
    assert not cm.contains(t.main_zones[0],(-90,9))
    assert cm.contains(t.note_zone,(99,99))
    assert not cm.contains(t.note_zone,(100,99))

def test_stack_offset_and_tiny():
    t=cm.build_topology([m((0,0,100,100)),m((0,100,100,200))])
    assert t.main_zones == ((0,0,10,10),(0,190,10,200))
    assert t.note_zone == (90,190,100,200)
    tiny=cm.build_topology([m((0,0,5,5))])
    assert not tiny.note_reachable
    assert tiny.diagnostics

def test_ambiguity_and_union_latch():
    t=cm.build_topology([m((-100,0,0,100)),m((0,0,100,100))],1)
    d=cm.EdgeDetector()
    assert d.sample(t,(-99,1)) == ()
    assert d.sample(t,(99,1)) == ()
    assert d.sample(t,(50,50)) == ("main_exit",)
    assert d.sample(t,(99,1)) == ("main_enter",)
    assert d.sample(t,(99,99)) == ("main_exit","note_enter")
    assert d.sample(t,(50,50)) == ("note_exit",)
    t2=cm.build_topology([m((0,0,5,5))],2)
    assert d.sample(t2,(1,1)) == ()
    assert d.sample(t2,(9,9)) == ()
    assert d.sample(t2,(1,1)) == ()

def test_generation_dpi_work_and_invalid():
    a=cm.build_topology([m((0,0,100,100))],1)
    b=cm.build_topology([m((0,0,100,100),(120,120),(0,0,100,90))],2)
    assert a.monitors != b.monitors
    d=cm.EdgeDetector()
    assert d.sample(a,(50,50)) == ()
    assert d.sample(b,(1,1)) == ()
    d.invalidate()
    assert d.sample(b,(1,1)) == ()
    with pytest.raises(ValueError):
        cm.build_topology([m((0,0,0,100))])

def wait_for(predicate,timeout=2):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        if predicate():
            return
        time.sleep(.005)
    assert predicate()

class Fake:
    def __init__(self):
        self.calls=[]
        self.point=(50,50)
        self.layout=(m((0,0,100,100)),)
        self.fail=False
    def monitors(self):
        self.calls.append(threading.get_ident())
        return self.layout
    def position(self):
        self.calls.append(threading.get_ident())
        if self.fail:
            raise OSError("synthetic read failure")
        return self.point

def test_worker_single_reader_failure_recovery_stop_restart():
    f=Fake()
    service=cm.CornerMonitor(lambda:f,interval=.01,refresh=.05)
    try:
        assert service.start()
        assert not service.start()
        wait_for(lambda:service.cursor()[2])
        assert [e.kind for e in service.drain()] == ["topology"]
        f.point=(1,1)
        wait_for(lambda:service.cursor()[1]>=3)
        assert [e.kind for e in service.drain()] == ["main_enter"]
        f.fail=True
        wait_for(lambda:not service.cursor()[2])
        assert [e.kind for e in service.drain()] == ["error"]
        f.fail=False
        wait_for(lambda:service.cursor()[2])
        assert [e.kind for e in service.drain()] == ["topology"]
        assert service.stop()
        assert len(set(f.calls))==1 and f.calls[0]!=threading.get_ident()
        count=len(f.calls)
        time.sleep(.03)
        assert len(f.calls)==count
        assert service.start()
        wait_for(lambda:service.cursor()[2])
        assert [e.kind for e in service.drain()] == ["topology"]
    finally:
        assert service.stop()

def test_overflow_resync_and_stale_generation():
    f=Fake()
    s=cm.CornerMonitor(lambda:f,interval=.01,refresh=.05,queue_limit=2)
    try:
        s.start()
        wait_for(lambda:s.cursor()[2])
        gen,seq,_=s.cursor()
        f.point=(1,1)
        wait_for(lambda:s.cursor()[1]>seq)
        seq=s.cursor()[1]
        f.point=(50,50)
        wait_for(lambda:s.cursor()[1]>seq)
        ev=s.drain()
        assert [e.kind for e in ev]==["resync"]
        assert ev[0].generation>gen
    finally:
        assert s.stop()
