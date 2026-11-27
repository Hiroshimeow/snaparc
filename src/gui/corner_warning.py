"""Root-owned warning surface; no modal loop or independent polling."""
import ctypes
from ctypes import wintypes
import threading
import tkinter as tk


class CornerWarningSurface:
    def __init__(self, root):
        self.root = root
        self.owner = threading.get_ident()
        self.window = None
        self.label = None

    def publish(self, warnings):
        if threading.get_ident() != self.owner:
            raise RuntimeError("Warning surface requires UI owner")
        if not warnings:
            if self.window is not None:
                self.window.withdraw()
            return
        if self.window is None:
            self.window = tk.Toplevel(self.root)
            self.window.withdraw()
            self.window.title("SnapArc display warning")
            self.label = tk.Label(self.window, justify="left", wraplength=480,
                                  padx=16, pady=16)
            self.label.pack(fill="both", expand=True)
            self.window.protocol("WM_DELETE_WINDOW", self.window.withdraw)
        self.label.configure(text="\n".join(warnings) +
                             "\nCheck Windows display settings.")
        self.window.update_idletasks()
        user = ctypes.WinDLL("user32", use_last_error=True)
        ancestor = user.GetAncestor
        ancestor.argtypes = [wintypes.HWND, wintypes.UINT]
        ancestor.restype = wintypes.HWND
        hwnd = ancestor(self.window.winfo_id(), 2)
        if not hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        show = user.SetWindowPos
        show.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                         ctypes.c_int, ctypes.c_int, wintypes.UINT]
        show.restype = wintypes.BOOL
        visible = user.IsWindowVisible
        visible.argtypes = [wintypes.HWND]
        visible.restype = wintypes.BOOL
        if not show(hwnd, None, 0, 0, 0, 0, 0x0057) or not visible(hwnd):
            raise OSError("Could not display SnapArc warning without activation")
