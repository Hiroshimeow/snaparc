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
        with pytest.raises(RuntimeError, match="injected"):
            surface.publish(("Synthetic warning",))
        assert surface.window is None and surface.label is None
        assert not root.winfo_children()
        monkeypatch.setattr(tk, "Label", original)
        surface.publish(("Synthetic warning",))
        assert surface.window.winfo_exists()
        surface.close()
    finally:
        root.destroy()
