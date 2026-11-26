# Promoted from independently verified synthetic/native read-only probes.
import ctypes
import sys
import threading
import time
import pytest
from src.core import corner_monitor as cm

def wait(pred):
    end=time.monotonic()+2
    while not pred() and time.monotonic()<end: time.sleep(.005)
    assert pred()
class Reader:
    fail=False
    def position(self):
        if self.fail: raise OSError("test failure")
        return (1,1)
    def monitors(self): return (cm.Monitor((0,0,100,100),(0,0,100,100)),)
def test_error_and_restart_payload_consistency():
    r=Reader(); s=cm.CornerMonitor(lambda:r,interval=.01)
    try:
        assert s.start(); wait(lambda:s.cursor()[2]); first,=s.drain()
        assert first.topology.generation==first.generation
        r.fail=True; wait(lambda:not s.cursor()[2]); e,=s.drain()
        assert e.kind=="error" and e.topology is None and e.generation>first.generation
        r.fail=False; wait(lambda:s.cursor()[2]); e2,=s.drain()
        assert e2.kind=="topology" and e2.topology.generation==e2.generation>e.generation
        assert s.stop(); e3,=s.drain()
        assert e3.kind=="stopped" and e3.topology is None
        assert s.start(); wait(lambda:s.cursor()[2]); e4,=s.drain()
        assert e4.kind=="topology" and e4.topology.generation==e4.generation>e3.generation
    finally: assert s.stop()
def test_concurrent_starts_single_reader():
    entered=threading.Event(); release=threading.Event()
    class Blocking(Reader):
        def position(self):
            entered.set(); assert release.wait(3); return (50,50)
    s=cm.CornerMonitor(Blocking,interval=.01)
    barrier=threading.Barrier(9); results=[]
    def starter():
        barrier.wait(); results.append(s.start())
    threads=[threading.Thread(target=starter) for _ in range(8)]
    try:
        for t in threads:t.start()
        barrier.wait()
        for t in threads:t.join(2); assert not t.is_alive()
        assert results.count(True)==1 and results.count(False)==7
        assert entered.wait(2)
        assert not s.stop(.01)
        assert not s.start()
        release.set(); wait(lambda:not s._thread.is_alive())
        assert not s.cursor()[2]
        assert all(e.topology is None for e in s.drain())
    finally: release.set(); assert s.stop()
