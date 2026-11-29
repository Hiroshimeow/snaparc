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

def test_owner_wires_distinct_notes_recorder_and_fail_closed_stt(tmp_path):
    root=tk.Tk()
    root.withdraw()
    bridge=SimpleNamespace(register=lambda *a,**kw:None,unregister=lambda *a:None)
    owner=None
    try:
        owner=NotesOwner.attach(root,bridge,tmp_path)
        assert owner.stt is not None
        assert owner.notes_recorder is not None
        assert owner.notes_recorder is not getattr(owner, "recorder", None)
        assert owner.notes_recorder.output_folder == str((tmp_path / "recordings").resolve())
        assert owner.stt.permission_fn() is False
        assert owner.surface.record_button.cget("state") == "normal"
    finally:
        _destroy_owned_root(root)


def test_owner_injected_offline_stt_updates_only_visible_target(tmp_path):
    class FakeRecorder:
        def __init__(self, output_folder):
            self.output_folder = output_folder
            self.is_recording = False
        def start_recording(self):
            self.is_recording = True
            return True
        def stop_recording(self):
            self.is_recording = False
            return str(tmp_path / "recordings" / "fake.wav")

    calls = []
    def transcribe(path, success, error):
        calls.append((path, success, error))
        return True

    root=tk.Tk()
    root.withdraw()
    bridge=SimpleNamespace(register=lambda *a,**kw:None,unregister=lambda *a:None)
    owner=None
    try:
        owner=NotesOwner.attach(
            root,
            bridge,
            tmp_path,
            stt_permission_fn=lambda: True,
            transcribe_fn=transcribe,
            recorder_factory=FakeRecorder,
        )
        a=owner.surface._active()["id"]
        owner.controller.edit("A")
        owner.controller.pin(a)
        b=owner.controller.document["draft"]["id"]
        owner.controller.reopen(a)
        owner.surface._load_editor()
        assert owner.surface.editor.get("1.0","end-1c")=="A"

        request=owner.stt.submit(b, tmp_path / "b.wav")
        assert request and len(calls)==1
        calls[0][1]("B transcript")
        root.update()

        assert owner.controller._find(owner.controller.document,b)["text"]=="B transcript"
        assert owner.surface._active()["id"]==a
        assert owner.surface.editor.get("1.0","end-1c")=="A"
    finally:
        _destroy_owned_root(root)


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
