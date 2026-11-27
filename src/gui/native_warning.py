"""Independent native warning surface on the existing UI thread."""
import ctypes
from ctypes import wintypes as W


class NativeWarning:
    def __init__(self):
        self.hwnd = None

    def _api(self):
        u = ctypes.WinDLL("user32", use_last_error=True)
        signatures = {
            "SystemParametersInfoW": ([W.UINT,W.UINT,ctypes.c_void_p,W.UINT],W.BOOL),
            "CreateWindowExW": ([W.DWORD,W.LPCWSTR,W.LPCWSTR,W.DWORD,
                                ctypes.c_int,ctypes.c_int,ctypes.c_int,ctypes.c_int,
                                W.HWND,W.HMENU,W.HINSTANCE,ctypes.c_void_p],W.HWND),
            "IsWindow": ([W.HWND],W.BOOL),
            "IsWindowVisible": ([W.HWND],W.BOOL),
            "SetWindowTextW": ([W.HWND,W.LPCWSTR],W.BOOL),
            "GetWindowTextLengthW": ([W.HWND],ctypes.c_int),
            "GetWindowTextW": ([W.HWND,W.LPWSTR,ctypes.c_int],ctypes.c_int),
            "ShowWindow": ([W.HWND,ctypes.c_int],W.BOOL),
            "MoveWindow": ([W.HWND,ctypes.c_int,ctypes.c_int,ctypes.c_int,ctypes.c_int,W.BOOL],W.BOOL),
            "DestroyWindow": ([W.HWND],W.BOOL),
        }
        for name,(args,result) in signatures.items():
            fn=getattr(u,name)
            fn.argtypes=args
            fn.restype=result
        return u

    def publish(self, text):
        u=self._api()
        area=W.RECT()
        if not u.SystemParametersInfoW(0x30,0,ctypes.byref(area),0):
            raise ctypes.WinError(ctypes.get_last_error())
        width=min(540,area.right-area.left)
        height=min(360,area.bottom-area.top)
        if width<100 or height<100:
            raise OSError("Display work area too small for warning")
        x=area.right-width
        y=area.bottom-height
        # Read-only multiline EDIT: wraps text and permits scrolling long warnings.
        text=text.replace("\r\n","\n").replace("\n","\r\n")
        if not self.hwnd or not u.IsWindow(self.hwnd):
            self.hwnd=u.CreateWindowExW(0x08000088,"EDIT",text,
                0x80801844 | 0x00200000, x,y,width,height,None,None,None,None)
            if not self.hwnd:
                raise ctypes.WinError(ctypes.get_last_error())
        if not u.SetWindowTextW(self.hwnd,text):
            raise ctypes.WinError(ctypes.get_last_error())
        if not u.MoveWindow(self.hwnd,x,y,width,height,True):
            raise ctypes.WinError(ctypes.get_last_error())
        buf=ctypes.create_unicode_buffer(u.GetWindowTextLengthW(self.hwnd)+1)
        u.GetWindowTextW(self.hwnd,buf,len(buf))
        if buf.value!=text:
            raise OSError("Native warning text verification failed")
        u.ShowWindow(self.hwnd,4)
        if not u.IsWindowVisible(self.hwnd):
            raise OSError("Native warning not visible")

    def hide(self):
        if self.hwnd:
            u=self._api()
            if u.IsWindow(self.hwnd):
                u.ShowWindow(self.hwnd,0)
                if u.IsWindowVisible(self.hwnd):
                    raise OSError("Native warning did not hide")
            else:
                self.hwnd=None

    def close(self):
        if self.hwnd:
            u=self._api()
            if u.IsWindow(self.hwnd) and not u.DestroyWindow(self.hwnd):
                raise ctypes.WinError(ctypes.get_last_error())
            self.hwnd=None
