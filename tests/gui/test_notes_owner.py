import tkinter as tk
from types import SimpleNamespace
from src.gui.notes_owner import NotesOwner

def _destroy_owned_root(root):
    # The fixture owns this root permanently; release its registry only after
    # the attached Notes resource group confirms a safe close.
    owner = getattr(root, "_notes_owner", None)
    if owner is not None:
        assert owner.close()
        assert root._notes_owner is owner
        del root._notes_owner
    root.destroy()

def test_root_singleton(tmp_path):
    root=tk.Tk()
    root.withdraw()
    subs={}
    bridge=SimpleNamespace(register=lambda key,cb,**kw:subs.update({key:cb}),
                           unregister=lambda key:subs.pop(key,None))
    try:
        owner=NotesOwner.attach(root,bridge,tmp_path)
        assert owner is NotesOwner.attach(root,bridge,tmp_path)
        assert owner.surface is not None and len(subs)==1
        assert owner.controller.writer is owner.writer
        assert owner.writer.metadata is not None
        owner.surface.editor.insert("1.0","isolated")
        assert owner.close()
        assert not subs
        from src.core.notes_store import NotesStore
        assert NotesStore(tmp_path).load()["draft"]["text"]=="isolated"
    finally:
        _destroy_owned_root(root)

def test_corrupt_blocks_writer(tmp_path):
    root=tk.Tk()
    root.withdraw()
    path=tmp_path/"notes.json"
    path.write_bytes(b"broken")
    try:
        owner=NotesOwner.attach(root,SimpleNamespace(),tmp_path)
        assert owner.writer is None and owner.surface is None
        assert owner.failure
        assert owner is NotesOwner.attach(root,SimpleNamespace(),tmp_path)
        assert path.read_bytes()==b"broken"
        assert owner.close()
    finally:
        _destroy_owned_root(root)

def test_recovery_control_retry(tmp_path):
    root=tk.Tk()
    root.withdraw()
    bridge=SimpleNamespace(register=lambda *a,**kw:None,unregister=lambda *a:None)
    owner=NotesOwner.attach(root,bridge,tmp_path)
    calls=[]
    try:
        owner.show_recovery(lambda: calls.append("retry"))
        root.update()
        assert owner.recovery.winfo_viewable()
        owner.retry_button.invoke()
        assert calls==["retry"]
        assert owner.close()
        assert owner.recovery is None
    finally:
        _destroy_owned_root(root)
