import threading
import time
from pathlib import Path

import pytest

from src.core.notes_controller import NotesController
from src.core.notes_store import NotesStore, NotesWriter
from src.services.notes_stt import NotesSttCoordinator


class Clock:
    def __init__(self):
        self.now = 0
        self.jobs = {}
        self.seq = 0

    def schedule(self, ms, cb):
        self.seq += 1
        self.jobs[self.seq] = cb
        return self.seq

    def cancel(self, job):
        self.jobs.pop(job, None)


class UiQueue:
    def __init__(self):
        self.callbacks = []
        self.dispatch_count = 0

    def dispatch(self, callback):
        self.dispatch_count += 1
        self.callbacks.append(callback)
        return len(self.callbacks)

    def drain(self):
        while self.callbacks:
            self.callbacks.pop(0)()


class FakeProvider:
    def __init__(self):
        self.calls = []

    def transcribe(self, path, on_success, on_error):
        call = {
            "path": str(path),
            "success": on_success,
            "error": on_error,
        }
        self.calls.append(call)
        return True


class FakeRecorder:
    def __init__(self, output_folder):
        self.output_folder = str(output_folder)
        self.is_recording = False
        self.last_saved_path = None
        self.start_calls = 0
        self.stop_calls = 0

    def start_recording(self):
        self.start_calls += 1
        self.is_recording = True
        return True

    def stop_recording(self):
        self.stop_calls += 1
        self.is_recording = False
        self.last_saved_path = str(Path(self.output_folder) / "capture.wav")
        return self.last_saved_path


@pytest.fixture
def notes_env(tmp_path):
    store = NotesStore(tmp_path)
    writer = NotesWriter(store.save)
    clock = Clock()
    controller = NotesController(
        store.load(),
        writer,
        clock.schedule,
        clock.cancel,
        lambda: clock.now,
    )
    try:
        yield store, writer, controller
    finally:
        if not controller.closed:
            controller.close(2)
        writer.close()


def _make_coordinator(controller, tmp_path, *, allowed=True, status=None, updated=None):
    provider = FakeProvider()
    ui = UiQueue()
    recorder = FakeRecorder(tmp_path / "recordings")
    coordinator = NotesSttCoordinator(
        controller,
        ui.dispatch,
        recorder,
        transcribe_fn=provider.transcribe,
        permission_fn=lambda: allowed,
        status_fn=status,
        note_updated_fn=updated,
    )
    return coordinator, provider, ui, recorder


def _active_id(controller):
    doc = controller.document
    return doc["active_id"] or doc["draft"]["id"]


def _text(controller, ident):
    doc = controller.document
    return controller._find(doc, ident)["text"]


def test_dispatch_to_a_then_switch_b_completion_only_changes_a(notes_env, tmp_path):
    _store, _writer, controller = notes_env
    a = _active_id(controller)
    controller.edit("A")
    controller.pin(a)
    b = controller.document["draft"]["id"]
    controller.reopen(b)

    coordinator, provider, ui, _recorder = _make_coordinator(controller, tmp_path)
    request_id = coordinator.submit(a, tmp_path / "a.wav")
    assert request_id and len(provider.calls) == 1

    controller.reopen(b)
    provider.calls[0]["success"]("from A")
    assert _text(controller, a) == "A"
    ui.drain()

    assert _text(controller, a) == "A\nfrom A"
    assert _text(controller, b) == ""
    assert coordinator.request_state(request_id) == "succeeded"


def test_pin_reopen_rename_after_dispatch_preserves_target_identity(notes_env, tmp_path):
    _store, _writer, controller = notes_env
    a = _active_id(controller)
    controller.edit("before")
    coordinator, provider, ui, _recorder = _make_coordinator(controller, tmp_path)
    request_id = coordinator.submit(a, tmp_path / "a.wav")

    controller.pin(a)
    controller.rename(a, "renamed")
    b = controller.document["draft"]["id"]
    controller.reopen(b)
    controller.reopen(a)
    controller.reopen(b)

    provider.calls[0]["success"]("after")
    ui.drain()

    assert _text(controller, a) == "before\nafter"
    assert controller._find(controller.document, a)["title"] == "renamed"
    assert _active_id(controller) == b
    assert coordinator.request_state(request_id) == "succeeded"


def test_duplicate_success_appends_once(notes_env, tmp_path):
    _store, _writer, controller = notes_env
    target = _active_id(controller)
    coordinator, provider, ui, _recorder = _make_coordinator(controller, tmp_path)
    request_id = coordinator.submit(target, tmp_path / "a.wav")

    provider.calls[0]["success"]("once")
    provider.calls[0]["success"]("once")
    ui.drain()

    assert _text(controller, target) == "once"
    assert coordinator.request_state(request_id) == "succeeded"


def test_success_then_duplicate_error_does_not_overwrite_success(notes_env, tmp_path):
    statuses = []
    _store, _writer, controller = notes_env
    target = _active_id(controller)
    coordinator, provider, ui, _recorder = _make_coordinator(
        controller, tmp_path, status=statuses.append
    )
    request_id = coordinator.submit(target, tmp_path / "a.wav")

    provider.calls[0]["success"]("kept")
    provider.calls[0]["error"](RuntimeError("late error"))
    ui.drain()

    assert _text(controller, target) == "kept"
    assert coordinator.request_state(request_id) == "succeeded"
    assert sum("late error" in item for item in statuses) == 0


def test_error_then_late_success_is_terminal_first_result(notes_env, tmp_path):
    statuses = []
    _store, _writer, controller = notes_env
    target = _active_id(controller)
    coordinator, provider, ui, _recorder = _make_coordinator(
        controller, tmp_path, status=statuses.append
    )
    request_id = coordinator.submit(target, tmp_path / "a.wav")

    provider.calls[0]["error"](RuntimeError("first error"))
    provider.calls[0]["success"]("too late")
    ui.drain()

    assert _text(controller, target) == ""
    assert coordinator.request_state(request_id) == "failed"
    assert sum("first error" in item for item in statuses) == 1


def test_two_requests_complete_reversed_route_to_original_notes(notes_env, tmp_path):
    _store, _writer, controller = notes_env
    a = _active_id(controller)
    controller.pin(a)
    b = controller.document["draft"]["id"]
    coordinator, provider, ui, _recorder = _make_coordinator(controller, tmp_path)

    req_a = coordinator.submit(a, tmp_path / "a.wav")
    req_b = coordinator.submit(b, tmp_path / "b.wav")
    provider.calls[1]["success"]("B result")
    provider.calls[0]["success"]("A result")
    ui.drain()

    assert _text(controller, a) == "A result"
    assert _text(controller, b) == "B result"
    assert coordinator.request_state(req_a) == "succeeded"
    assert coordinator.request_state(req_b) == "succeeded"


def test_worker_callback_marshals_once_before_controller_mutation(notes_env, tmp_path):
    _store, _writer, controller = notes_env
    target = _active_id(controller)
    coordinator, provider, ui, _recorder = _make_coordinator(controller, tmp_path)
    coordinator.submit(target, tmp_path / "a.wav")

    thread = threading.Thread(target=lambda: provider.calls[0]["success"]("worker"))
    thread.start()
    thread.join(1)

    assert ui.dispatch_count == 1
    assert _text(controller, target) == ""
    ui.drain()
    assert _text(controller, target) == "worker"


def test_callback_queued_then_coordinator_close_does_not_mutate(notes_env, tmp_path):
    _store, _writer, controller = notes_env
    target = _active_id(controller)
    coordinator, provider, ui, _recorder = _make_coordinator(controller, tmp_path)
    request_id = coordinator.submit(target, tmp_path / "a.wav")

    provider.calls[0]["success"]("queued")
    coordinator.close()
    ui.drain()

    assert _text(controller, target) == ""
    assert coordinator.request_state(request_id) == "closed"


@pytest.mark.parametrize(
    ("callback_name", "payload"),
    [("success", "late"), ("error", RuntimeError("late error"))],
)
def test_callback_after_controller_close_never_dispatches_ui(
    notes_env, tmp_path, callback_name, payload
):
    _store, _writer, controller = notes_env
    target = _active_id(controller)
    coordinator, provider, ui, _recorder = _make_coordinator(controller, tmp_path)
    request_id = coordinator.submit(target, tmp_path / "a.wav")
    assert ui.dispatch_count == 0
    assert controller.close(2)

    provider.calls[0][callback_name](payload)

    assert ui.dispatch_count == 0
    assert ui.callbacks == []
    assert _text(controller, target) == ""
    assert coordinator.request_state(request_id) == "closed"


@pytest.mark.parametrize(
    ("callback_name", "payload"),
    [("success", "late"), ("error", RuntimeError("late error"))],
)
def test_callback_after_coordinator_close_never_dispatches_ui(
    notes_env, tmp_path, callback_name, payload
):
    _store, _writer, controller = notes_env
    target = _active_id(controller)
    coordinator, provider, ui, _recorder = _make_coordinator(controller, tmp_path)
    request_id = coordinator.submit(target, tmp_path / "a.wav")
    coordinator.close()

    provider.calls[0][callback_name](payload)

    assert ui.dispatch_count == 0
    assert ui.callbacks == []
    assert _text(controller, target) == ""
    assert coordinator.request_state(request_id) == "closed"


@pytest.mark.parametrize(
    ("callback_name", "payload"),
    [("success", "late"), ("error", RuntimeError("late error"))],
)
def test_controller_close_wins_atomic_admission_race(
    notes_env, tmp_path, callback_name, payload
):
    from contextlib import nullcontext

    _store, _writer, controller = notes_env
    target = _active_id(controller)
    coordinator, provider, ui, _recorder = _make_coordinator(controller, tmp_path)
    request_id = coordinator.submit(target, tmp_path / "a.wav")
    ready = threading.Event()
    go = threading.Event()

    def worker():
        ready.set()
        assert go.wait(1)
        provider.calls[0][callback_name](payload)

    thread = threading.Thread(target=worker)
    gate = getattr(controller, "lifecycle_lock", nullcontext())
    with gate:
        thread.start()
        assert ready.wait(1)
        go.set()
        time.sleep(0.05)
        assert controller.close(2)
    thread.join(1)

    assert not thread.is_alive()
    assert ui.dispatch_count == 0
    assert ui.callbacks == []
    assert _text(controller, target) == ""
    assert coordinator.request_state(request_id) == "closed"


@pytest.mark.parametrize(
    ("callback_name", "payload"),
    [("success", "late"), ("error", RuntimeError("late error"))],
)
def test_coordinator_close_wins_atomic_admission_race(
    notes_env, tmp_path, callback_name, payload
):
    from contextlib import nullcontext

    _store, _writer, controller = notes_env
    target = _active_id(controller)
    coordinator, provider, ui, _recorder = _make_coordinator(controller, tmp_path)
    request_id = coordinator.submit(target, tmp_path / "a.wav")
    ready = threading.Event()
    go = threading.Event()

    def worker():
        ready.set()
        assert go.wait(1)
        provider.calls[0][callback_name](payload)

    thread = threading.Thread(target=worker)
    gate = getattr(coordinator, "admission_lock", nullcontext())
    with gate:
        thread.start()
        assert ready.wait(1)
        go.set()
        time.sleep(0.05)
        coordinator.close()
    thread.join(1)

    assert not thread.is_alive()
    assert ui.dispatch_count == 0
    assert ui.callbacks == []
    assert _text(controller, target) == ""
    assert coordinator.request_state(request_id) == "closed"


@pytest.mark.parametrize(
    ("callback_name", "payload"),
    [("success", "queued"), ("error", RuntimeError("queued error"))],
)
def test_dispatch_admission_wins_before_controller_close_allows_one_ui_callback(
    notes_env, tmp_path, callback_name, payload
):
    _store, _writer, controller = notes_env
    target = _active_id(controller)
    coordinator, provider, ui, _recorder = _make_coordinator(controller, tmp_path)
    request_id = coordinator.submit(target, tmp_path / "a.wav")

    provider.calls[0][callback_name](payload)
    assert ui.dispatch_count == 1
    assert len(ui.callbacks) == 1

    assert controller.close(2)
    ui.drain()

    assert _text(controller, target) == ""
    assert coordinator.request_state(request_id) == "closed"


def test_surface_teardown_guard_avoids_tk_callback_but_keeps_target_mutation(notes_env, tmp_path):
    surface_alive = [True]
    tk_calls = []
    _store, _writer, controller = notes_env
    target = _active_id(controller)

    def status(message):
        if surface_alive[0]:
            tk_calls.append(("status", message))

    def updated(ident):
        if surface_alive[0]:
            tk_calls.append(("updated", ident))

    coordinator, provider, ui, _recorder = _make_coordinator(
        controller, tmp_path, status=status, updated=updated
    )
    coordinator.submit(target, tmp_path / "a.wav")
    tk_calls.clear()
    surface_alive[0] = False

    provider.calls[0]["success"]("late but targeted")
    ui.drain()

    assert _text(controller, target) == "late but targeted"
    assert tk_calls == []


def test_live_permission_false_makes_zero_provider_calls_and_preserves_content(notes_env, tmp_path):
    statuses = []
    _store, _writer, controller = notes_env
    target = _active_id(controller)
    controller.edit("keep")
    coordinator, provider, _ui, _recorder = _make_coordinator(
        controller, tmp_path, allowed=False, status=statuses.append
    )

    request_id = coordinator.submit(target, tmp_path / "private.wav")

    assert provider.calls == []
    assert _text(controller, target) == "keep"
    assert coordinator.request_state(request_id) == "failed"
    assert any("permission" in item.lower() for item in statuses)


def test_recording_freezes_target_and_uses_notes_owned_path(notes_env, tmp_path):
    _store, _writer, controller = notes_env
    a = _active_id(controller)
    controller.pin(a)
    b = controller.document["draft"]["id"]
    coordinator, provider, ui, recorder = _make_coordinator(controller, tmp_path)

    assert coordinator.toggle_recording(a)
    assert recorder.is_recording
    assert Path(recorder.output_folder) == (tmp_path / "recordings")
    controller.reopen(b)
    assert coordinator.toggle_recording(b)
    assert not recorder.is_recording
    assert len(provider.calls) == 1

    provider.calls[0]["success"]("belongs to A")
    ui.drain()
    assert _text(controller, a) == "belongs to A"
    assert _text(controller, b) == ""


def test_notes_stt_module_has_no_main_float_delivery_dependencies():
    source = Path("src/services/notes_stt.py").read_text(encoding="utf-8")
    forbidden = ("FLOAT_WINDOW_LIST", "FloatAudioOutputSink", "screenshot_history", "src/rec_list")
    for marker in forbidden:
        assert marker not in source
