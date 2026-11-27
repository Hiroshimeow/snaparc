"""Root diagnostic wiring, without loading live application configuration."""
import ast
from pathlib import Path
from types import SimpleNamespace

import pytest


def test_root_diagnostic_constructor_wiring():
    # Execute only the real constructor prefix through bridge creation.
    tree = ast.parse(Path("main.py").read_text(encoding="utf-8"))
    app = next(n for n in tree.body if isinstance(n, ast.ClassDef)
               and n.name == "ScreenshotApp")
    init = next(n for n in app.body if isinstance(n, ast.FunctionDef)
                and n.name == "__init__")
    calls = []
    root = SimpleNamespace(withdraw=lambda: calls.append("withdraw"))
    surface = SimpleNamespace(publish=lambda warnings: None)
    def bridge(owner, **kwargs):
        calls.append((owner, kwargs))
        return object()
    def surface_factory(owner):
        assert owner is root
        return surface
    prefix = []
    for stmt in init.body:
        prefix.append(stmt)
        if any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
               and n.func.id == "CornerBridge" for n in ast.walk(stmt)):
            break
    ns = {"self": SimpleNamespace(), "tk": SimpleNamespace(Tk=lambda: root),
          "CornerBridge": bridge, "CornerWarningSurface": surface_factory}
    exec(compile(ast.Module(body=prefix, type_ignores=[]), "main.py", "exec"), ns)
    assert calls[0] == "withdraw"
    assert calls[1] == (root, {"diagnostic": surface.publish})
    assert ns["self"]._corner_warning is surface

def test_warning_recreates_destroyed_child():
    import tkinter as tk
    from src.gui.corner_warning import CornerWarningSurface
    root = tk.Tk()
    root.withdraw()
    try:
        surface = CornerWarningSurface(root)
        surface.publish(("Synthetic display warning",))
        previous = surface.window
        previous.destroy()
        surface.publish(())
        assert surface.window is None
        surface.publish(("Synthetic display warning",))
        assert surface.window is not previous
        assert surface.window.winfo_exists()
        surface.close()
        surface.close()
        assert surface.window is None and surface.label is None
        with pytest.raises(RuntimeError):
            surface.publish(("Late warning",))
    finally:
        root.destroy()


def test_warning_partial_construction_retry(monkeypatch):
    import tkinter as tk
    from src.gui.corner_warning import CornerWarningSurface
    root = tk.Tk()
    root.withdraw()
    try:
        surface = CornerWarningSurface(root)
        original = tk.Label
        def fail(*args, **kwargs):
            raise RuntimeError("injected label construction failure")
        monkeypatch.setattr(tk, "Label", fail)
        fallback = surface._fallback.publish
        monkeypatch.setattr(surface._fallback, "publish", fail)
        with pytest.raises(RuntimeError, match="injected"):
            surface.publish(("Synthetic warning",))
        assert surface.window is None and surface.label is None
        assert not root.winfo_children()
        monkeypatch.setattr(tk, "Label", original)
        monkeypatch.setattr(surface._fallback, "publish", fallback)
        surface.publish(("Synthetic warning",))
        assert surface.window.winfo_exists()
        surface.close()
    finally:
        root.destroy()

def test_warning_native_fallback_recovery_and_close(monkeypatch):
    import ctypes
    from ctypes import wintypes
    import tkinter as tk
    from src.gui import corner_warning as cw
    root = tk.Tk()
    root.withdraw()
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    user.IsWindowVisible.restype = wintypes.BOOL
    user.IsWindow.argtypes = [wintypes.HWND]
    user.IsWindow.restype = wintypes.BOOL
    user.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user.GetWindowTextLengthW.restype = ctypes.c_int
    user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user.GetWindowTextW.restype = ctypes.c_int
    original = ctypes.WinDLL
    class FailedPrimary:
        def __getattr__(self, name):
            if name == "SetWindowPos":
                return lambda *args: False
            return getattr(user, name)
    monkeypatch.setattr(cw.ctypes, "WinDLL", lambda name, **kw:
                        FailedPrimary() if name == "user32" else original(name, **kw))
    surface = cw.CornerWarningSurface(root)
    try:
        surface.publish(("Synthetic display warning",))
        hwnd = surface._fallback.hwnd
        assert hwnd and user.IsWindowVisible(hwnd)
        assert surface.window is None
        buf = ctypes.create_unicode_buffer(user.GetWindowTextLengthW(hwnd)+1)
        user.GetWindowTextW(hwnd, buf, len(buf))
        assert "Synthetic display warning" in buf.value
        assert "Check Windows display settings." in buf.value
        assert root.state() == "withdrawn"
        surface.publish(())
        assert not user.IsWindowVisible(hwnd)
        surface.publish(("Changed synthetic warning",))
        assert surface._fallback.hwnd == hwnd and user.IsWindowVisible(hwnd)
        surface.close()
        assert not user.IsWindow(hwnd)
        surface.close()
    finally:
        surface.close()
        root.destroy()
