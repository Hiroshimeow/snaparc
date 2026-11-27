import tkinter as tk
from types import SimpleNamespace
from src.gui.sticky_notes import StickyNotes

def test_corner_truth_table_and_hide(tmp_path):
    from src.core.notes_store import NotesStore, NotesWriter
    from src.core.notes_controller import NotesController
    root = tk.Tk()
    root.withdraw()
    store = NotesStore(tmp_path)
    writer = NotesWriter(store.save)
    import time
    c = NotesController(store.load(), writer, root.after, root.after_cancel, time.monotonic)
    calls = []
    subs = {}
    def register(key, callback, **kw):
        subs[key] = (callback, kw)
    bridge = SimpleNamespace(register=register, unregister=lambda k: subs.pop(k, None))
    active = [False]
    focus = SimpleNamespace(is_foreground=lambda w: active[0], request=lambda w: calls.append("raise"))
    note = None
    try:
        note = StickyNotes(root, c, bridge, focus=focus)
        assert note.window.state() == "withdrawn"
        cb, kw = next(iter(subs.values()))
        assert kw["kind"] == "note_enter" and kw["alive"]()
        cb(None)
        assert note.window.state() != "withdrawn"
        cb(None)
        assert len(calls) == 2
        note.editor.insert("1.0", "retained")
        active[0] = True
        cb(None)
        assert note.window.state() == "withdrawn"
        assert store.load()["draft"]["text"] == "retained"
        cb(None)
        assert note.editor.get("1.0", "end-1c") == "retained"
        assert note.hide()
        assert note.window.state() == "withdrawn"
        assert note.close()
        assert not subs and not kw["alive"]()
    finally:
        writer.close()
        root.destroy()

def test_close_retains_window_until_destroyed(tmp_path, monkeypatch):
    import time
    from src.core.notes_store import NotesStore, NotesWriter
    from src.core.notes_controller import NotesController
    root = tk.Tk()
    root.withdraw()
    store = NotesStore(tmp_path)
    writer = NotesWriter(store.save)
    c = NotesController(store.load(), writer, root.after, root.after_cancel, time.monotonic)
    subs = {}
    bridge = SimpleNamespace(register=lambda key, cb, **kw: subs.update({key: (cb, kw)}),
                             unregister=lambda key: subs.pop(key, None))
    note = StickyNotes(root, c, bridge, focus=SimpleNamespace())
    original = note.window.destroy
    try:
        cb, kw = next(iter(subs.values()))
        def fail():
            raise tk.TclError("injected destroy failure")
        monkeypatch.setattr(note.window, "destroy", fail)
        assert not note.close()
        assert c.closed and not note.closed and note.window.winfo_exists()
        assert not kw["alive"]()
        cb(None)
        assert not note.close()
        monkeypatch.setattr(note.window, "destroy", original)
        assert note.close()
        assert not note.window.winfo_exists() and not subs
        assert note.close()
    finally:
        monkeypatch.setattr(note.window, "destroy", original)
        writer.close()
        root.destroy()
