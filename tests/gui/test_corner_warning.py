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
        monkeypatch.setitem(surface._fallback.__dict__, "publish", fail)
        with pytest.raises(RuntimeError, match="injected"):
            surface.publish(("Synthetic warning",))
        assert surface.window is None and surface.label is None
        assert not root.winfo_children()
        monkeypatch.setattr(tk, "Label", original)
        monkeypatch.delitem(surface._fallback.__dict__, "publish")
        surface.publish(("Synthetic warning",))
        assert surface.window.winfo_exists()
        surface.close()
    finally:
        monkeypatch.undo()
        root.destroy()
        if "surface" in locals():
            assert "publish" not in surface._fallback.__dict__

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

@pytest.mark.parametrize("close_failures", [0, 1, 2])
def test_warning_shutdown_failure_preserves_startup_error(close_failures, capsys):
    # Execute actual application methods with no live config or provider.
    tree = ast.parse(Path("main.py").read_text(encoding="utf-8"))
    app = next(n for n in tree.body if isinstance(n, ast.ClassDef)
               and n.name == "ScreenshotApp")
    methods = [n for n in app.body if isinstance(n, ast.FunctionDef)
               and n.name in ("run", "on_exit")]
    ns = {"sys": SimpleNamespace(argv=["test"]), "FLOAT_WINDOW_LIST": [],
          "NotesOwner": SimpleNamespace(attach=lambda *args: None),
          "os": __import__("os"), "BASE_DIR": "unused-test-path"}
    exec(compile(ast.Module(body=methods, type_ignores=[]), "main.py", "exec"), ns)
    calls = []
    def record(name):
        return lambda *args: calls.append(name)
    def start():
        calls.append("bridge.start")
        raise RuntimeError("original startup error")
    def stop():
        calls.append("bridge.stop")
        return True
    def close():
        calls.append("warning.close")
        if calls.count("warning.close") <= close_failures:
            raise OSError("injected native destruction failure")
    root = SimpleNamespace(_corner_bridge=SimpleNamespace(start=start, stop=stop),
                           quit=record("root.quit"), destroy=record("root.destroy"), _w=".",
                           tk=SimpleNamespace(call=lambda *args: () if "root.destroy" in calls else (".",)))
    state = SimpleNamespace(root=root, _corner_warning=SimpleNamespace(close=close),
        animator=SimpleNamespace(stop_animation=record("animator")),
        input_handler=SimpleNamespace(stop_mouse_listener=record("mouse")),
        hotkey_manager=SimpleNamespace(stop=record("hotkey")),
        _capture_stop=SimpleNamespace(set=record("capture.stop")),
        _capture_queue=SimpleNamespace(put=record("capture.queue")),
        _capture_worker=None, _cleanup_temp_files=record("cleanup"),
        screenshot_chat_module=None, icon=None, restart_requested=False)
    state.on_exit = lambda *args: ns["on_exit"](state, *args)
    with pytest.raises(RuntimeError, match="original startup error"):
        ns["run"](state)
    expected_attempts = 1 if close_failures == 0 else 2
    assert calls == ["bridge.start", "bridge.stop"] + ["warning.close"]*expected_attempts + [
        "animator", "mouse", "hotkey", "capture.stop", "capture.queue",
        "cleanup", "root.quit", "root.destroy"]
    if close_failures == 2:
        assert "injected native destruction failure" in capsys.readouterr().out

def test_warning_retains_primary_on_destroy_failure(monkeypatch):
    import tkinter as tk
    from src.gui.corner_warning import CornerWarningSurface
    root = tk.Tk()
    root.withdraw()
    surface = CornerWarningSurface(root)
    try:
        surface.publish(("old warning",))
        old = surface.window
        def fail():
            raise tk.TclError("injected destroy failure")
        monkeypatch.setitem(old.__dict__, "destroy", fail)
        def primary(warnings):
            raise OSError("primary delivery failed")
        monkeypatch.setitem(surface.__dict__, "_primary", primary)
        with pytest.raises(tk.TclError):
            surface.publish(("new warning",))
        assert surface.window is old and old.winfo_exists()
        monkeypatch.delitem(old.__dict__, "destroy")
        surface.publish(("new warning",))
        assert not old.winfo_exists()
        assert surface._fallback.hwnd
        surface.close()
    finally:
        # Restore absent instance entries before native teardown.
        monkeypatch.undo()
        try:
            surface.close()
        finally:
            root.destroy()
            if "old" in locals():
                assert "destroy" not in old.__dict__
            assert "_primary" not in surface.__dict__
