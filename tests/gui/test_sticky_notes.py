import tkinter as tk
from types import SimpleNamespace
from src.gui.sticky_notes import StickyNotes

def test_window_geometry_restores_and_persists_metadata(tmp_path):
    import time
    from src.core.notes_store import NotesStore, NotesWriter
    from src.core.notes_metadata import NotesMetadataStore
    from src.core.notes_controller import NotesController

    root = tk.Tk()
    root.withdraw()
    content = NotesStore(tmp_path)
    metadata_store = NotesMetadataStore(tmp_path)
    metadata = metadata_store.load()
    metadata.update(x=123, y=234, width=460, height=270)
    assert metadata_store.save(metadata)
    writer = NotesWriter(content.save, metadata_save=metadata_store.save)
    controller = NotesController(
        content.load(), writer, root.after, root.after_cancel,
        time.monotonic, metadata=metadata,
    )
    bridge = SimpleNamespace(register=lambda *a, **kw: None, unregister=lambda *a: None)
    note = None
    try:
        note = StickyNotes(root, controller, bridge, focus=SimpleNamespace())
        note.window.deiconify()
        root.update()
        assert note.window.geometry().startswith("460x270+123+234")
        note.window.geometry("480x290+145+256")
        root.update()
        note._geometry_changed()
        expected = {
            "x": note.window.winfo_x(),
            "y": note.window.winfo_y(),
            "width": note.window.winfo_width(),
            "height": note.window.winfo_height(),
        }
        assert controller.flush()
        saved = NotesMetadataStore(tmp_path).load()
        assert {key: saved[key] for key in expected} == expected
    finally:
        if note is not None:
            note.close()
        writer.close()
        root.destroy()


def test_record_button_uses_injected_notes_stt_and_stable_active_id(tmp_path):
    import time
    from src.core.notes_store import NotesStore, NotesWriter
    from src.core.notes_controller import NotesController

    class FakeStt:
        def __init__(self):
            self.targets = []
        def toggle_recording(self, ident):
            self.targets.append(ident)
            return True

    root = tk.Tk()
    root.withdraw()
    store = NotesStore(tmp_path)
    writer = NotesWriter(store.save)
    c = NotesController(store.load(), writer, root.after, root.after_cancel, time.monotonic)
    bridge = SimpleNamespace(register=lambda *a, **kw: None, unregister=lambda *a: None)
    stt = FakeStt()
    note = None
    try:
        note = StickyNotes(root, c, bridge, focus=SimpleNamespace(), stt=stt)
        assert note.record_button.cget("state") == "normal"
        target = note._active()["id"]
        note.record_button.invoke()
        assert stt.targets == [target]
    finally:
        if note is not None:
            note.close()
        writer.close()
        root.destroy()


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
        monkeypatch.setitem(note.window.__dict__, "destroy", fail)
        assert not note.close()
        assert c.closed and not note.closed and note.window.winfo_exists()
        assert not kw["alive"]()
        cb(None)
        assert not note.close()
        monkeypatch.setitem(note.window.__dict__, "destroy", original)
        assert note.close()
        assert not note.window.winfo_exists() and not subs
        assert note.close()
    finally:
        # Restore inherited methods as absent instance entries, before owner teardown.
        monkeypatch.undo()
        writer.close()
        root.destroy()
        assert "destroy" not in vars(note.window)

import pytest

@pytest.mark.parametrize("failure", ["join", "unregister", "save", "disable"])
def test_close_edit_admission(tmp_path, monkeypatch, failure):
    import time
    from src.core.notes_store import NotesStore, NotesWriter
    from src.core.notes_controller import NotesController
    root = tk.Tk()
    root.withdraw()
    store = NotesStore(tmp_path)
    def fail(*args, **kwargs):
        raise RuntimeError("injected failure")
    writer = NotesWriter(fail if failure == "save" else store.save)
    c = NotesController(store.load(), writer, root.after, root.after_cancel, time.monotonic)
    subs = {}
    bridge = SimpleNamespace(register=lambda key, cb, **kw: subs.update({key: (cb, kw)}),
                             unregister=lambda key: subs.pop(key, None))
    note = StickyNotes(root, c, bridge, focus=SimpleNamespace(request=lambda w: None))
    original_close = writer.close
    original_unregister = bridge.unregister
    original_configure = note.editor.configure
    try:
        note._corner(None)
        root.update()
        note.editor.insert("1.0", "saved")
        root.update()
        if failure == "join":
            monkeypatch.setattr(writer, "close", lambda *a: False)
        elif failure == "unregister":
            bridge.unregister = fail
        elif failure == "disable":
            monkeypatch.setitem(note.editor.__dict__, "configure", fail)
        assert not note.close()
        if failure in ("save", "disable"):
            assert not c.closed and note.alive()
            assert note.editor.cget("state") == "normal"
            note.editor.insert("end", " extra")
            root.update()
            assert c.document["draft"]["text"] == "saved extra"
        else:
            assert c.closed and not note.alive()
            assert note.editor.cget("state") == "disabled"
            note.editor.insert("end", " extra")
            assert note.editor.get("1.0", "end-1c") == "saved"
        writer._content.save = store.save
        monkeypatch.setattr(writer, "close", original_close)
        monkeypatch.setitem(note.editor.__dict__, "configure", original_configure)
        bridge.unregister = original_unregister
        assert note.close()
        assert not note.window.winfo_exists() and not subs
        assert store.load()["draft"]["text"] == ("saved extra" if failure in ("save", "disable") else "saved")
    finally:
        # Undo injected instance methods before closing the writer and Tk owner.
        monkeypatch.undo()
        writer.close()
        root.destroy()
        assert "configure" not in vars(note.editor)
