"""Root-owned warning surface; no modal loop or independent polling."""
import ctypes
from ctypes import wintypes
import threading
import tkinter as tk
from src.gui.native_warning import NativeWarning


class CornerWarningSurface:
    def __init__(self, root):
        self.root = root
        self.owner = threading.get_ident()
        self.closed = False
        self._fallback = NativeWarning()
        self.window = None
        self.label = None

    def _assert_owner(self):
        if threading.get_ident() != self.owner:
            raise RuntimeError("Warning surface requires UI owner")

    @staticmethod
    def _exists(widget):
        try:
            return widget is not None and bool(widget.winfo_exists())
        except tk.TclError:
            return False

    def _discard(self):
        window = self.window
        if self._exists(window):
            window.destroy()
            if self._exists(window):
                raise RuntimeError("Warning window destruction incomplete")
        self.window = None
        self.label = None

    def close(self):
        self._assert_owner()
        self.closed = True
        try:
            self._discard()
        finally:
            self._fallback.close()

    def publish(self, warnings):
        self._assert_owner()
        if self.closed:
            raise RuntimeError("Warning surface is closed")
        if not self._exists(self.root):
            raise RuntimeError("Warning root is destroyed")
        if not warnings:
            try:
                self._primary(warnings)
            finally:
                self._fallback.hide()
            return
        try:
            self._primary(warnings)
        except Exception:
            self._discard()
            self._fallback.publish("SnapArc display warning\n" +
                                   "\n".join(warnings) +
                                   "\nCheck Windows display settings.")
        else:
            self._fallback.hide()

    def _primary(self, warnings):
        if not self._exists(self.window) or not self._exists(self.label):
            self._discard()
        if not warnings:
            if self.window is not None:
                self.window.withdraw()
            return
        if self.window is None:
            window = tk.Toplevel(self.root)
            self.window = window
            try:
                window.withdraw()
                window.title("SnapArc display warning")
                label = tk.Label(window, justify="left", wraplength=480,
                                 padx=16, pady=16)
                label.pack(fill="both", expand=True)
                window.protocol("WM_DELETE_WINDOW", window.withdraw)
            except Exception:
                self._discard()
                raise
            self.window, self.label = window, label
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
