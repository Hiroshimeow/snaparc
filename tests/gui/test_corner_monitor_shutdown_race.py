# Promoted from independently verified synthetic/native read-only probes.
import ctypes
import sys
import threading
import time
import pytest
from src.core import corner_monitor as cm

def wait(pred):
    deadline=time.monotonic()+2
    while not pred() and time.monotonic()<deadline:
        time.sleep(.005)
    assert pred()

class Reader:
    point=(50,50)
    def position(self): return self.point
    def monitors(self): return (cm.Monitor((0,0,100,100),(0,0,100,100)),)

def test_stop_between_stop_check_and_publish():
    reader=Reader()
    entered=threading.Event()
    release=threading.Event()
    class Delayed(cm.CornerMonitor):
        def _publish(self,kinds):
            entered.set()
            assert release.wait(2)
            return super()._publish(kinds)
    s=Delayed(lambda:reader,interval=.01)
    try:
        assert s.start()
        wait(lambda:s.cursor()[2])
        s.drain()
        reader.point=(1,1)
        assert entered.wait(2)
        assert not s.stop(.01)
        assert not s.start()
        assert not s.cursor()[2]
        events=s.drain()
        assert [e.kind for e in events]==["stop_timeout"]
        assert all(e.topology is None for e in events)
        release.set()
        wait(lambda:not s._thread.is_alive())
        assert not s.drain()
        assert s.start()
        wait(lambda:s.cursor()[2])
        events=s.drain()
        assert not any(e.kind.endswith("_enter") for e in events)
        assert all(e.topology is None or e.topology.generation==e.generation for e in events)
    finally:
        release.set()
        assert s.stop()
    assert not s.cursor()[2]
    assert all(e.topology is None for e in s.drain())
