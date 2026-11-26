"""Shared native cursor/topology worker. No Tk imports or worker GUI calls."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import ctypes
from ctypes import wintypes
import threading
import time
from typing import Callable

Rect = tuple[int, int, int, int]
Point = tuple[int, int]


@dataclass(frozen=True, order=True)
class Monitor:
    rect: Rect
    work_area: Rect
    dpi: tuple[int, int] | None = None


@dataclass(frozen=True)
class Topology:
    generation: int
    monitors: tuple[Monitor, ...]
    main_zones: tuple[Rect, ...]
    note_zone: Rect
    note_reachable: bool
    diagnostics: tuple[str, ...]


@dataclass(frozen=True)
class Transition:
    generation: int
    kind: str
    sequence: int
    timestamp: float
    topology: Topology | None = None
    diagnostic: str = ""


def valid_rect(rect: Rect) -> bool:
    l, t, r, b = rect
    return l < r and t < b


def contains(rect: Rect, point: Point) -> bool:
    l, t, r, b = rect
    x, y = point
    return l <= x < r and t <= y < b


def overlap(a: Rect, b: Rect) -> bool:
    return max(a[0], b[0]) < min(a[2], b[2]) and max(a[1], b[1]) < min(a[3], b[3])


def zone(rect: Rect, corner: str) -> Rect:
    l, t, r, b = rect
    return (l if corner.endswith("left") else max(l, r-10),
            t if corner.startswith("top") else max(t, b-10),
            min(r, l+10) if corner.endswith("left") else r,
            min(b, t+10) if corner.startswith("top") else b)


def exposed(rect: Rect, monitors: tuple[Monitor, ...], corner: str) -> bool:
    l, t, r, b = rect
    z = zone(rect, corner)
    top = corner.startswith("top")
    left = corner.endswith("left")
    x, y = (l if left else r-1), (t if top else b-1)
    dx, dy = (-1 if left else 1), (-1 if top else 1)
    probes = ((x+dx,y), (x,y+dy), (x+dx,y+dy))
    for m in monitors:
        o = m.rect
        if o == rect:
            continue
        a, c, e, f = o
        horiz = max(a,z[0]) < min(e,z[2])
        vert = max(c,z[1]) < min(f,z[3])
        hgap = t-f if top else c-b
        vgap = l-e if left else a-r
        if (horiz and 0 <= hgap <= 40) or (vert and 0 <= vgap <= 40):
            return False
        if any(contains(o,p) for p in probes):
            return False
    return True


def build_topology(monitors, generation=0) -> Topology:
    # Deterministic geometry ordering, work area/DPI are part of identity.
    normalized = tuple(sorted({m for m in monitors if valid_rect(m.rect)
                                and valid_rect(m.work_area)},
                               key=lambda m: (m.rect,m.work_area,m.dpi or (0,0))))
    if not normalized:
        raise ValueError("no valid native monitor rectangles")
    diag = []
    zones = []
    for m in normalized:
        corners = ("top_left","bottom_left","top_right","bottom_right")
        picked = next((c for c in corners if exposed(m.rect,normalized,c)),None)
        if picked is None:
            picked = "top_left"
            diag.append(f"Main corner fallback TL: {m.rect}")
        zones.append(zone(m.rect,picked))
    target = max(normalized,key=lambda m: (m.rect[3],m.rect[2],m.rect))
    nz = zone(target.rect,"bottom_right")
    reachable = (nz[2]-nz[0] == 10 and nz[3]-nz[1] == 10
                 and exposed(target.rect,normalized,"bottom_right")
                 and not any(m.rect != target.rect and overlap(m.rect,nz) for m in normalized))
    if not reachable:
        diag.append(f"Notes bottom-right corner unreachable: {nz}")
    if any(overlap(z,nz) for z in zones):
        diag.append(f"Notes/main corner overlap: {nz}")
    return Topology(generation,normalized,tuple(zones),nz,reachable,tuple(diag))


def membership(topology: Topology, point: Point) -> tuple[bool,bool,bool]:
    main = any(contains(z,point) for z in topology.main_zones)
    note = contains(topology.note_zone,point)
    ambiguous = note and (main or not topology.note_reachable)
    return main,note,ambiguous


class EdgeDetector:
    """Latch first actual sample, invalidation and topology changes; union main zones."""
    def __init__(self):
        self.generation = None
        self.main = self.note = self.blocked = False

    def invalidate(self):
        self.generation = None

    def sample(self, topology: Topology, point: Point) -> tuple[str,...]:
        main,note,ambiguous = membership(topology,point)
        if self.generation != topology.generation:
            self.generation = topology.generation
            self.main,self.note,self.blocked = main,note,ambiguous
            return ()
        if ambiguous:
            self.blocked = True
        if self.blocked:
            self.main,self.note = main,note
            if not main and not note:
                self.blocked = False
            return ()
        events = []
        if self.main != main:
            events.append("main_enter" if main else "main_exit")
        if self.note != note:
            events.append("note_enter" if note else "note_exit")
        self.main,self.note = main,note
        return tuple(events)


class NativeCursor:
    """Win32 ABI bindings, initialized on worker; never queries Tk."""
    def __init__(self):
        self.user32 = ctypes.WinDLL("user32",use_last_error=True)
        self.get_cursor = self.user32.GetCursorPos
        self.get_cursor.argtypes = [ctypes.POINTER(wintypes.POINT)]
        self.get_cursor.restype = wintypes.BOOL
        self.callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HANDLE,
            wintypes.HDC,ctypes.POINTER(wintypes.RECT),wintypes.LPARAM)
        self.enum = self.user32.EnumDisplayMonitors
        self.enum.argtypes = [wintypes.HDC,ctypes.POINTER(wintypes.RECT),
                              self.callback_type,wintypes.LPARAM]
        self.enum.restype = wintypes.BOOL
        class Info(ctypes.Structure):
            _fields_ = [("cbSize",wintypes.DWORD),("rcMonitor",wintypes.RECT),
                        ("rcWork",wintypes.RECT),("dwFlags",wintypes.DWORD)]
        self.info_type = Info
        self.info = self.user32.GetMonitorInfoW
        self.info.argtypes = [wintypes.HANDLE,ctypes.POINTER(Info)]
        self.info.restype = wintypes.BOOL
        try:
            self.dpi = ctypes.WinDLL("shcore",use_last_error=True).GetDpiForMonitor
            self.dpi.argtypes = [wintypes.HANDLE,ctypes.c_int,
                                 ctypes.POINTER(wintypes.UINT),ctypes.POINTER(wintypes.UINT)]
            self.dpi.restype = ctypes.c_long
        except (OSError,AttributeError):
            self.dpi = None

    def position(self) -> Point:
        p = wintypes.POINT()
        if not self.get_cursor(ctypes.byref(p)):
            raise ctypes.WinError(ctypes.get_last_error())
        return p.x,p.y

    def monitors(self) -> tuple[Monitor,...]:
        out = []
        errors = []
        def rect(r):
            return r.left,r.top,r.right,r.bottom
        @self.callback_type
        def callback(handle,hdc,prc,data):
            try:
                info = self.info_type()
                info.cbSize = ctypes.sizeof(info)
                if not self.info(handle,ctypes.byref(info)):
                    raise ctypes.WinError(ctypes.get_last_error())
                dpi = None
                if self.dpi is not None:
                    x,y = wintypes.UINT(),wintypes.UINT()
                    if self.dpi(handle,0,ctypes.byref(x),ctypes.byref(y)) == 0:
                        dpi = (x.value,y.value)
                out.append(Monitor(rect(info.rcMonitor),rect(info.rcWork),dpi))
                return True
            except Exception as exc:
                errors.append(exc)
                return False
        ok = self.enum(None,None,callback,0)
        if errors:
            raise errors[0]
        if not ok or not out:
            raise OSError("EnumDisplayMonitors returned no valid result")
        return tuple(out)


class CornerMonitor:
    """One owned reader thread. UI drains bounded transition/control queue."""
    def __init__(self, native_factory: Callable = NativeCursor, *, interval=.15,
                 refresh=3., queue_limit=64, clock=time.monotonic):
        if interval <= 0 or refresh <= 0 or queue_limit < 2:
            raise ValueError("invalid monitor timing/capacity")
        self.factory,self.interval,self.refresh = native_factory,interval,refresh
        self.limit,self.clock = queue_limit,clock
        self._lock = threading.Lock()
        self._lifecycle = threading.Lock()
        self._events = deque()
        self._stop = threading.Event()
        self._thread = None
        self._generation = 0
        self._sequence = 0
        self._topology = None
        self._valid = False

    def cursor(self):
        """Subscription watermark and validity, sampled under lock."""
        with self._lock:
            return self._generation,self._sequence,self._valid

    def snapshot(self):
        """Atomically capture the current watermark and immutable valid topology."""
        with self._lock:
            return (self._generation, self._sequence, self._valid,
                    self._topology if self._valid else None)

    def drain(self):
        with self._lock:
            events = tuple(e for e in self._events if e.generation == self._generation)
            self._events.clear()
            return events

    def _emit_locked(self, kind, diagnostic=""):
        self._sequence += 1
        self._events.append(Transition(self._generation,kind,self._sequence,
            self.clock(),self._topology,diagnostic))

    def _reset_locked(self, topology, kind, diagnostic=""):
        self._generation += 1
        self._topology = None
        if topology is not None:
            self._topology = Topology(self._generation,topology.monitors,
                topology.main_zones,topology.note_zone,topology.note_reachable,
                topology.diagnostics)
        self._valid = topology is not None
        self._events.clear()
        self._emit_locked(kind,diagnostic)
        return self._topology

    def _reset(self, topology, kind, diagnostic=""):
        with self._lock:
            if self._stop.is_set():
                return None
            return self._reset_locked(topology,kind,diagnostic)

    def _publish(self, kinds):
        with self._lock:
            if self._stop.is_set() or not self._valid:
                return None
            if len(self._events)+len(kinds) > self.limit:
                self._generation += 1
                t = self._topology
                self._topology = Topology(self._generation,t.monitors,t.main_zones,
                    t.note_zone,t.note_reachable,t.diagnostics)
                self._events.clear()
                self._emit_locked("resync","Corner queue overflow; old transitions discarded")
            else:
                for kind in kinds:
                    self._emit_locked(kind)
            return self._topology

    def start(self):
        with self._lifecycle:
            if self._thread is not None and self._thread.is_alive():
                return False
            with self._lock:
                self._stop.clear()
                self._reset_locked(None,"starting")
            self._thread = threading.Thread(target=self._run,name="SnapArcCornerMonitor",daemon=True)
            self._thread.start()
            return True

    def stop(self, timeout=2.):
        with self._lifecycle:
            with self._lock:
                self._stop.set()
                self._reset_locked(None,"stopping")
            if self._thread is not None:
                self._thread.join(timeout)
                if self._thread.is_alive():
                    with self._lock:
                        self._reset_locked(None,"stop_timeout","Corner reader still in flight")
                    return False
            with self._lock:
                self._reset_locked(None,"stopped")
            return True

    def _run(self):
        reader = None
        topology = None
        detector = EdgeDetector()
        next_refresh = 0.
        deadline = self.clock()
        last_error = None
        while not self._stop.is_set():
            try:
                if reader is None:
                    reader = self.factory()
                now = self.clock()
                candidate = None
                if topology is None or now >= next_refresh:
                    candidate = build_topology(reader.monitors())
                    next_refresh = now+self.refresh
                point = reader.position()
                if self._stop.is_set():
                    break
                if candidate is not None and (topology is None or candidate.monitors != topology.monitors):
                    topology = self._reset(candidate,"topology")
                if topology is None:
                    break
                kinds = detector.sample(topology,point)
                if kinds:
                    topology = self._publish(kinds)
                    if topology is None:
                        break
                    # Resync on overflow latches this actual sample, not a synthetic entry.
                    detector.sample(topology,point)
                last_error = None
            except Exception as exc:
                message = f"Native corner monitor unavailable: {exc}"
                if message != last_error:
                    self._reset(None,"error",message)
                    last_error = message
                topology = None
                detector.invalidate()
            deadline += self.interval
            now = self.clock()
            if deadline <= now:
                deadline = now+self.interval
            self._stop.wait(max(0.,deadline-now))
