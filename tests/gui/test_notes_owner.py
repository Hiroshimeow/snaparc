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
        assert owner.stt.transcribe_fn is None
        assert owner.stt_dispatcher is None
        assert owner.stt.dispatch_ui(lambda: None) is False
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


def test_owner_close_holds_stt_admission_through_surface_close():
    import threading

    class FakeStt:
        def __init__(self):
            self.admission_lock = threading.RLock()
            self.closed = False
        def close(self):
            with self.admission_lock:
                self.closed = True

    class FakeDispatcher:
        def __init__(self):
            self.closed = False
        def close(self):
            self.closed = True

    class ProbeSurface:
        def __init__(self, stt):
            self.stt = stt
            self.worker_acquired = None
        def close(self):
            acquired = threading.Event()
            done = threading.Event()
            def worker():
                got = self.stt.admission_lock.acquire(timeout=0.05)
                self.worker_acquired = got
                if got:
                    self.stt.admission_lock.release()
                acquired.set()
                done.set()
            thread = threading.Thread(target=worker)
            thread.start()
            assert acquired.wait(1)
            assert self.worker_acquired is False
            thread.join(1)
            return True

    owner = NotesOwner.__new__(NotesOwner)
    owner.ready = True
    owner.stt = FakeStt()
    owner.stt_dispatcher = FakeDispatcher()
    owner.surface = ProbeSurface(owner.stt)
    owner.warning = SimpleNamespace(close=lambda: None)
    owner.recovery = None
    owner.retry_button = None

    assert owner.close() is True
    assert owner.stt.closed is True
    assert owner.stt_dispatcher.closed is True


def test_owner_close_failure_releases_admission_without_closing_stt():
    import threading

    class FakeStt:
        def __init__(self):
            self.admission_lock = threading.RLock()
            self.closed = False
        def close(self):
            self.closed = True

    owner = NotesOwner.__new__(NotesOwner)
    owner.ready = True
    owner.stt = FakeStt()
    owner.stt_dispatcher = SimpleNamespace(closed=False, close=lambda: None)
    owner.surface = SimpleNamespace(close=lambda: False)
    owner.warning = SimpleNamespace(close=lambda: None)
    owner.recovery = None
    owner.retry_button = None

    assert owner.close() is False
    assert owner.stt.closed is False
    assert owner.stt.admission_lock.acquire(timeout=0.1) is True
    owner.stt.admission_lock.release()


def test_queued_success_discarded_by_owner_close_is_not_false_success(tmp_path):
    import threading

    class FakeRecorder:
        def __init__(self, output_folder):
            self.output_folder = output_folder
            self.is_recording = False

    calls = []
    def transcribe(path, success, error):
        calls.append((success, error))
        return True

    root = tk.Tk()
    root.withdraw()
    bridge = SimpleNamespace(register=lambda *a, **kw: None, unregister=lambda *a: None)
    owner = None
    try:
        owner = NotesOwner.attach(
            root,
            bridge,
            tmp_path,
            stt_permission_fn=lambda: True,
            transcribe_fn=transcribe,
            recorder_factory=FakeRecorder,
        )
        target = owner.surface._active()["id"]
        request_id = owner.stt.submit(target, tmp_path / "queued.wav")

        thread = threading.Thread(target=lambda: calls[0][0]("queued success"))
        thread.start()
        thread.join(1)
        assert not thread.is_alive()
        assert len(owner.stt_dispatcher._queue) == 1
        assert owner.controller._find(owner.controller.document, target)["text"] == ""
        assert owner.stt.request_state(request_id) != "succeeded"

        assert owner.close() is True

        assert len(owner.stt_dispatcher._queue) == 0
        assert owner.controller._find(owner.controller.document, target)["text"] == ""
        assert owner.stt.request_state(request_id) == "closed"
    finally:
        if owner is not None and not owner.controller.closed:
            owner.close()
        if getattr(root, "_notes_owner", None) is not None:
            del root._notes_owner
        root.destroy()


def test_queued_success_applied_before_close_preserves_succeeded(tmp_path):
    import threading
    import time

    class FakeRecorder:
        def __init__(self, output_folder):
            self.output_folder = output_folder
            self.is_recording = False

    calls = []
    def transcribe(path, success, error):
        calls.append((success, error))
        return True

    root = tk.Tk()
    root.withdraw()
    bridge = SimpleNamespace(register=lambda *a, **kw: None, unregister=lambda *a: None)
    owner = None
    try:
        owner = NotesOwner.attach(
            root,
            bridge,
            tmp_path,
            stt_permission_fn=lambda: True,
            transcribe_fn=transcribe,
            recorder_factory=FakeRecorder,
        )
        target = owner.surface._active()["id"]
        request_id = owner.stt.submit(target, tmp_path / "applied.wav")
        thread = threading.Thread(target=lambda: calls[0][0]("applied success"))
        thread.start()
        thread.join(1)
        assert not thread.is_alive()

        deadline = time.monotonic() + 1.0
        while owner.stt.request_state(request_id) != "succeeded" and time.monotonic() < deadline:
            root.update()
            time.sleep(0.005)

        assert owner.controller._find(owner.controller.document, target)["text"] == "applied success"
        assert owner.stt.request_state(request_id) == "succeeded"
        assert owner.close() is True
        assert owner.stt.request_state(request_id) == "succeeded"
    finally:
        if owner is not None and not owner.controller.closed:
            owner.close()
        if getattr(root, "_notes_owner", None) is not None:
            del root._notes_owner
        root.destroy()


def test_queued_error_discarded_by_owner_close_becomes_closed_without_error_ui(tmp_path):
    import threading

    class FakeRecorder:
        def __init__(self, output_folder):
            self.output_folder = output_folder
            self.is_recording = False

    calls = []
    def transcribe(path, success, error):
        calls.append((success, error))
        return True

    root = tk.Tk()
    root.withdraw()
    bridge = SimpleNamespace(register=lambda *a, **kw: None, unregister=lambda *a: None)
    owner = None
    try:
        owner = NotesOwner.attach(
            root,
            bridge,
            tmp_path,
            stt_permission_fn=lambda: True,
            transcribe_fn=transcribe,
            recorder_factory=FakeRecorder,
        )
        target = owner.surface._active()["id"]
        request_id = owner.stt.submit(target, tmp_path / "error.wav")
        before = owner.surface.status.get()

        thread = threading.Thread(target=lambda: calls[0][1](RuntimeError("queued error")))
        thread.start()
        thread.join(1)
        assert not thread.is_alive()
        assert len(owner.stt_dispatcher._queue) == 1
        assert owner.stt.request_state(request_id) != "failed"

        assert owner.close() is True

        assert owner.stt.request_state(request_id) == "closed"
        assert owner.surface.status.get() == before
        assert owner.controller._find(owner.controller.document, target)["text"] == ""
    finally:
        if owner is not None and not owner.controller.closed:
            owner.close()
        if getattr(root, "_notes_owner", None) is not None:
            del root._notes_owner
        root.destroy()


def test_real_tk_provider_callback_vs_owner_close_is_bounded(tmp_path):
    import threading
    import time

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
        calls.append((success, error))
        return True

    for callback_index in (0, 1):
        root = tk.Tk()
        root.withdraw()
        bridge = SimpleNamespace(register=lambda *a, **kw: None,
                                 unregister=lambda *a: None)
        owner = None
        try:
            owner = NotesOwner.attach(
                root,
                bridge,
                tmp_path / f"case-{callback_index}",
                stt_permission_fn=lambda: True,
                transcribe_fn=transcribe,
                recorder_factory=FakeRecorder,
            )
            target = owner.surface._active()["id"]
            request_id = owner.stt.submit(
                target,
                tmp_path / f"case-{callback_index}" / "capture.wav",
            )
            success, error = calls[-1]
            callback = success if callback_index == 0 else error
            payload = "late" if callback_index == 0 else RuntimeError("late error")
            ready = threading.Event()
            go = threading.Event()

            def worker():
                ready.set()
                assert go.wait(1)
                callback(payload)

            thread = threading.Thread(target=worker)
            thread.start()
            assert ready.wait(1)
            started = time.monotonic()
            go.set()
            assert owner.close() is True
            elapsed = time.monotonic() - started
            thread.join(1)

            assert elapsed < 1.0
            assert not thread.is_alive()
            assert owner.controller.closed is True
            assert owner.stt.request_state(request_id) == "closed"
            assert owner.stt_dispatcher._closed is True
            assert len(owner.stt_dispatcher._queue) == 0
            assert owner.controller._find(owner.controller.document, target)["text"] == ""
        finally:
            if owner is not None and not owner.controller.closed:
                owner.close()
            if getattr(root, "_notes_owner", None) is not None:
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
