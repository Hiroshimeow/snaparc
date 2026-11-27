"""Physical desktop placement, using signed native coordinates on Windows."""
import ctypes
from ctypes import wintypes


def fit_work_area(rect, areas):
    l, t, r, b = rect
    areas = sorted(a for a in areas if a[0] < a[2] and a[1] < a[3])
    if not areas or l >= r or t >= b:
        raise ValueError("Invalid window or work area")
    if any(a <= l and c <= t and r <= e and b <= f for a,c,e,f in areas):
        return rect
    def score(area):
        a,c,e,f = area
        overlap = max(0,min(r,e)-max(l,a))*max(0,min(b,f)-max(t,c))
        distance = max(a-r,l-e,0)**2 + max(c-b,t-f,0)**2
        return -overlap,distance,area
    a,c,e,f = min(areas,key=score)
    w,h = min(r-l,e-a),min(b-t,f-c)
    x,y = max(a,min(l,e-w)),max(c,min(t,f-h))
    return x,y,x+w,y+h


def clamp_native_window(win, topology, current):
    """Move an existing wrapper HWND without activation, visibility or z-order changes."""
    user = ctypes.WinDLL("user32", use_last_error=True)
    ancestor = user.GetAncestor
    ancestor.argtypes = [wintypes.HWND,wintypes.UINT]
    ancestor.restype = wintypes.HWND
    get_rect = user.GetWindowRect
    get_rect.argtypes = [wintypes.HWND,ctypes.POINTER(wintypes.RECT)]
    get_rect.restype = wintypes.BOOL
    move = user.SetWindowPos
    move.argtypes = [wintypes.HWND,wintypes.HWND,ctypes.c_int,ctypes.c_int,
                     ctypes.c_int,ctypes.c_int,wintypes.UINT]
    move.restype = wintypes.BOOL
    context = user.SetThreadDpiAwarenessContext
    context.argtypes = [ctypes.c_void_p]
    context.restype = ctypes.c_void_p
    # Match native monitor coordinates, even under a system-aware Tk process.
    old = context(ctypes.c_void_p(-4))
    if not old:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        hwnd = ancestor(win.winfo_id(),2)
        rect = wintypes.RECT()
        if not hwnd or not get_rect(hwnd,ctypes.byref(rect)):
            raise ctypes.WinError(ctypes.get_last_error())
        before = rect.left,rect.top,rect.right,rect.bottom
        areas = [m.work_area for m in topology.monitors]
        target = fit_work_area(before, areas)
        if target == before or not current():
            return
        x,y,r,b = target
        if not move(hwnd,None,x,y,r-x,b-y,0x0014):
            raise ctypes.WinError(ctypes.get_last_error())
        if not current():
            return
        read_ok = get_rect(hwnd, ctypes.byref(rect))
        error = ctypes.get_last_error()
        if not current():
            return
        if not read_ok:
            raise ctypes.WinError(error)
        actual = rect.left, rect.top, rect.right, rect.bottom
        if fit_work_area(actual, areas) != actual:
            raise OSError("Window remains outside the available work areas after placement")

    finally:
        context(old)
