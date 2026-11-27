"""Fake-Win32 recovery tests: no DLL loading, native windows or live inputs."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import threading

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "src/gui/native_notes_recovery.py"
SPEC = importlib.util.spec_from_file_location("native_notes_recovery_under_test", SOURCE)
native = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(native)


class FakeAPI:
    def __init__(self, events=()):
        self.events = list(events)
        self.calls = []
        self.alive = set()
        self.callback = None
        self.registration = None
        self.failure = None
        self.owned_here = True
        self.destroy_failures = 0
        self.destroy_noops = 0
        self.unregister_failure = False
        self.default_error = None
        self.observer = None

    def register(self, name, callback):
        self.calls.append("register")
        if self.failure == "register":
            raise OSError("register unavailable")
        self.callback = callback
        self.registration = {"name": name, "callback": callback}
        return self.registration

    def create_host(self, registration):
        self.calls.append("create_host")
        assert registration is self.registration
        if self.failure == "host":
            raise OSError("parent unavailable")
        self.alive.add(100)
        return 100

    def create_text(self, parent, text):
        self.calls.append("create_text")
        assert parent in self.alive
        if self.failure == "text":
            raise OSError("text unavailable")
        self.alive.add(101)
        return 101

    def create_button(self, parent, control_id):
        self.calls.append("create_button")
        assert parent in self.alive and control_id == 101
        if self.failure == "button":
            raise OSError("button unavailable")
        self.alive.add(102)
        return 102

    def is_window(self, hwnd):
        return hwnd in self.alive

    def owned(self, hwnd, registration):
        return self.owned_here and hwnd == 100 and registration is self.registration

    def children_owned(self, hwnd, text, button):
        return hwnd == 100 and text == 101 and button == 102 and {100, 101, 102} <= self.alive

    def wake(self, hwnd):
        assert hwnd == 100 and hwnd in self.alive
        self.calls.append("wake")

    def text(self, hwnd, value):
        assert hwnd in self.alive
        self.calls.append(("text", value))

    def enable(self, hwnd, enabled):
        assert hwnd in self.alive
        self.calls.append(("enabled", enabled))

    def show(self, hwnd, button):
        self.calls.append("show")
        assert hwnd in self.alive and button in self.alive
        if self.failure == "show":
            raise OSError("visibility unavailable")

    def get_message(self, hwnd):
        self.calls.append("get_message")
        assert hwnd == 100
        assert self.events, "A broken loop must not turn into unbounded test polling"
        event = self.events.pop(0)
        if callable(event):
            return event(self)
        if event == "quit":
            return 0, None
        if event == "error":
            return -1, None
        return 1, event

    def dispatch(self, message):
        self.calls.append("dispatch")
        if message == "click":
            self.callback(100, native.NativeNotesRecovery.WM_COMMAND, 101, 102)
        elif message == "close":
            self.callback(100, native.NativeNotesRecovery.WM_CLOSE, 0, 0)
        elif message == "destroy_external":
            self.alive.clear()
            self.callback(100, native.NativeNotesRecovery.WM_DESTROY, 0, 0)
        elif isinstance(message, tuple):
            self.callback(*message)
        else:
            self.callback(100, 0x400, 0, 0)
        if self.observer:
            self.observer(message)

    def default(self, *args):
        if self.default_error is not None:
            raise self.default_error
        return 0

    def destroy(self, hwnd):
        self.calls.append("destroy")
        assert hwnd == 100 and self.alive
        if self.destroy_failures:
            self.destroy_failures -= 1
            raise OSError("destroy failed")
        if self.destroy_noops:
            self.destroy_noops -= 1
            return
        self.alive.clear()
        self.callback(100, native.NativeNotesRecovery.WM_DESTROY, 0, 0)

    def unregister(self, registration):
        self.calls.append("unregister")
        assert not self.alive and registration is self.registration
        if self.unregister_failure:
            raise OSError("unregister failed")


def host_for(events):
    api = FakeAPI(events)
    return native.NativeNotesRecovery(api=api), api


def test_only_explicit_retry_may_close_and_quit_or_x_are_not_authority():
    host, api = host_for(["close", "quit", "click", "close", "click"])
    retries = []
    def retry():
        retries.append(threading.get_ident())
        assert api.alive == {100, 101, 102}
        assert not host.closed
        return len(retries) == 2
    assert host.wait(retry, detail="Tk recovery failed") is True
    assert retries == [threading.get_ident()] * 2
    assert host.notes_close_verified and host.closed and host.quit_requested
    assert not api.alive and host.registration is None
    assert api.calls.count("get_message") == 5
    assert api.calls.count("destroy") == api.calls.count("unregister") == 1


@pytest.mark.parametrize("message", [
    (999, 0x111, 101, 102), (100, 0x111, 102, 102),
    (100, 0x111, 101 | (1 << 16), 102), (100, 0x111, 101, 999),
])
def test_foreign_or_non_click_commands_do_not_retry(message):
    host, api = host_for([message, "click"])
    calls = []
    assert host.wait(lambda: calls.append("retry") or True, detail="test")
    assert calls == ["retry"] and api.calls.count("get_message") == 2


@pytest.mark.parametrize("failure", [RuntimeError("retry failed"), KeyboardInterrupt(), SystemExit(2)])
def test_retry_exception_keeps_same_host_until_another_explicit_retry(failure):
    host, api = host_for(["click", "close", "click"])
    calls = []
    def retry():
        calls.append("retry")
        if len(calls) == 1:
            raise failure
        assert host.hwnd == 100 and host.registration is api.registration
        return True
    assert host.wait(retry, detail="test")
    assert calls == ["retry", "retry"]
    assert api.calls.count("create_host") == 1
    assert api.calls.count("get_message") == 3


@pytest.mark.parametrize("value", [1, "true", object()])
def test_truthy_unverified_result_does_not_authorize_close(value):
    host, api = host_for(["click", "click"])
    results = iter([value, True])
    assert host.wait(lambda: next(results), detail="test")
    assert api.calls.count("get_message") == 2


def test_message_error_is_explicit_and_does_not_destroy_or_spin():
    host, api = host_for(["error"])
    with pytest.raises(native.NativeRecoveryUnavailable, match="GetMessageW"):
        host.wait(lambda: pytest.fail("no explicit Retry"), detail="test")
    assert api.calls.count("get_message") == 1
    assert host.hwnd == 100 and host.registration is api.registration
    assert not host.notes_close_verified and not host.closed
    assert "destroy" not in api.calls


@pytest.mark.parametrize("delivery", ["sent_before_quit", "queued"])
def test_callback_baseexception_is_recorded_and_handled_in_python(delivery):
    host, api = host_for([])
    failure = KeyboardInterrupt("C callback must not raise")
    api.default_error = failure
    def sent(current):
        assert current.callback(100, 0x400, 0, 0) == 0
        return 0, None
    api.events = [sent] if delivery == "sent_before_quit" else ["unknown"]
    with pytest.raises(native.NativeRecoveryUnavailable, match="callback failed") as caught:
        host.wait(lambda: pytest.fail("no Retry"), detail="test")
    assert caught.value.__cause__ is failure
    assert api.calls.count("get_message") == 1
    assert not host.quit_requested and not host.closed and api.alive


@pytest.mark.parametrize("stage", ["register", "host", "text", "button", "show"])
def test_partial_construction_is_retained_and_never_reported_closed(stage):
    host, api = host_for([])
    api.failure = stage
    with pytest.raises(native.NativeRecoveryUnavailable):
        host.wait(lambda: pytest.fail("no Retry"), detail="test")
    assert not host.closed and not host.notes_close_verified
    assert "get_message" not in api.calls and "destroy" not in api.calls
    if stage in {"text", "button", "show"}:
        assert host.hwnd == 100 and host.registration is api.registration
        assert 100 in api.alive


@pytest.mark.parametrize("failure", ["raise", "still_live"])
def test_failed_destroy_waits_for_explicit_cleanup_retry_without_reclosing_notes(failure):
    host, api = host_for(["click", "close", "click"])
    api.destroy_failures = int(failure == "raise")
    api.destroy_noops = int(failure == "still_live")
    retries = []
    assert host.wait(lambda: retries.append("close_notes") or True, detail="test")
    assert retries == ["close_notes"]
    assert api.calls.count("get_message") == 3
    assert api.calls.count("destroy") == 2 and api.calls.count("unregister") == 1
    assert host.closed and host.notes_close_verified


def test_unregistration_failure_does_not_drop_callback_or_claim_success():
    host, api = host_for(["click"])
    api.unregister_failure = True
    with pytest.raises(native.NativeRecoveryUnavailable):
        host.wait(lambda: True, detail="test")
    assert host.notes_close_verified and not host.closed
    assert host.registration is api.registration
    assert not api.alive and api.callback is not None
    assert api.calls.count("get_message") == 1


def test_owner_thread_check_precedes_every_native_allocation():
    host, api = host_for([])
    host.owner = -1
    with pytest.raises(native.NativeRecoveryUnavailable, match="owner thread"):
        host.wait(lambda: True, detail="test")
    assert not api.calls


def test_foreign_window_identity_after_wait_prevents_retry():
    host, api = host_for([])
    def change(current):
        current.owned_here = False
        return 1, "click"
    api.events = [change]
    with pytest.raises(native.NativeRecoveryUnavailable, match="ownership was lost"):
        host.wait(lambda: pytest.fail("foreign window"), detail="test")
    assert "dispatch" not in api.calls and "destroy" not in api.calls


def test_external_native_destruction_is_not_verified_notes_closure():
    host, api = host_for(["destroy_external"])
    with pytest.raises(native.NativeRecoveryUnavailable, match="ownership was lost"):
        host.wait(lambda: pytest.fail("no explicit Retry"), detail="test")
    assert not host.notes_close_verified and not host.closed
    assert host.registration is api.registration and "unregister" not in api.calls


def test_completed_host_cannot_be_reused_for_another_notes_owner():
    host, api = host_for(["click"])
    assert host.wait(lambda: True, detail="test")
    before = list(api.calls)
    with pytest.raises(native.NativeRecoveryUnavailable, match="cannot be reused"):
        host.wait(lambda: pytest.fail("stale authorization"), detail="test")
    assert api.calls == before


def test_callback_failure_during_creation_is_checked_before_children():
    host, api = host_for([])
    original = api.create_host
    api.default_error = SystemExit(4)
    def create(registration):
        hwnd = original(registration)
        assert api.callback(hwnd, 0x400, 0, 0) == 0
        return hwnd
    api.create_host = create
    with pytest.raises(native.NativeRecoveryUnavailable, match="callback failed"):
        host.wait(lambda: pytest.fail("no Retry"), detail="test")
    assert "create_text" not in api.calls and host.hwnd == 100


def test_x64_message_and_window_prototypes_without_loading_real_dll(monkeypatch):
    calls = []
    class Function:
        def __init__(self, name):
            self.name = name
        def __call__(self, *args):
            calls.append(self.name)
            return 1
    class DLL:
        def __init__(self):
            self.functions = {}
        def __getattr__(self, name):
            return self.functions.setdefault(name, Function(name))
    libraries = {}
    def fake_dll(name, **kwargs):
        assert kwargs == {"use_last_error": True}
        return libraries.setdefault(name, DLL())
    monkeypatch.setattr(native.ctypes, "WinDLL", fake_dll)
    api = native._Win32()
    assert not calls
    assert api.u.GetMessageW.restype is native.ctypes.c_int
    assert api.u.DispatchMessageW.restype is native.ctypes.c_ssize_t
    assert api.u.DefWindowProcW.restype is native.ctypes.c_ssize_t
    assert native.ctypes.sizeof(api.u.CreateWindowExW.restype) == native.ctypes.sizeof(native.ctypes.c_void_p)
    assert api.u.GetWindowThreadProcessId.restype is native.W.DWORD
    assert api.u.DestroyWindow.argtypes == [native.W.HWND]


@pytest.mark.parametrize("stage", ["destroy", "unregister"])
def test_callback_failure_during_native_cleanup_cannot_authorize_exit(stage):
    host, api = host_for(["click"])
    original = getattr(api, stage)
    failure = KeyboardInterrupt("teardown callback failed")
    def fail_after(*args):
        result = original(*args)
        host._callback_error = failure
        return result
    setattr(api, stage, fail_after)
    with pytest.raises(native.NativeRecoveryUnavailable, match="callback failed"):
        host.wait(lambda: True, detail="test")
    assert host.notes_close_verified and not host.closed
    assert host.registration is api.registration


@pytest.mark.parametrize("child", [101, 102])
def test_disappearing_native_controls_cannot_be_called_a_usable_hold(child):
    host, api = host_for([])
    def lose_control(current):
        current.alive.remove(child)
        return 1, "close"
    api.events = [lose_control]
    with pytest.raises(native.NativeRecoveryUnavailable, match="controls"):
        host.wait(lambda: pytest.fail("no live Retry"), detail="test")
    assert not host.closed and not host.notes_close_verified
    assert api.calls.count("get_message") == 1


@pytest.mark.parametrize("stage", ["get_message", "dispatch"])
def test_keyboard_interrupt_in_native_wait_stays_event_driven(stage):
    host, api = host_for([])
    def interrupt(current):
        raise KeyboardInterrupt()
    if stage == "get_message":
        api.events = [interrupt, "click"]
    else:
        api.events = ["interrupt", "click"]
        dispatch = api.dispatch
        def interrupted_dispatch(message):
            if message == "interrupt":
                raise KeyboardInterrupt()
            return dispatch(message)
        api.dispatch = interrupted_dispatch
    calls = []
    assert host.wait(lambda: calls.append("retry") or True, detail="test")
    assert calls == ["retry"] and api.calls.count("get_message") == 2


def test_real_main_methods_compose_with_real_native_host_and_fake_win32_only():
    from test_notes_run_recovery import app_fixture, StartupFailure
    app, root, notes, calls, original, _ = app_fixture()
    root.actions = ["wait_error"]
    host, api = host_for(["close", "quit", "click", "click"])
    clicks = []
    def observe(message):
        if message == "click":
            clicks.append(message)
            notes.allowed = len(clicks) == 2
        assert not getattr(app, "_exit_authorized", False)
    api.observer = observe
    app._wait_for_notes_exit.__func__.__globals__["NativeNotesRecovery"] = lambda: host
    destroy = api.destroy
    def before_destroy(hwnd):
        assert notes.closed and not getattr(app, "_exit_authorized", False)
        return destroy(hwnd)
    api.destroy = before_destroy
    with pytest.raises(StartupFailure) as caught:
        app.run()
    assert caught.value is original
    assert host.closed and host.notes_close_verified and notes.closed
    assert app._exit_authorized and root.destroy_calls == 1
    assert clicks == ["click", "click"]


def test_sent_retry_wakes_getmessage_without_calling_application_inside_wndproc():
    host, api = host_for([])
    retries = []
    def sent_click(current):
        assert current.callback(100, native.NativeNotesRecovery.WM_COMMAND, 101, 102) == 0
        assert not retries
        assert "wake" in current.calls, "A sent notification needs a queued owner-window wake"
        return 1, "wake"
    api.events = [sent_click]
    assert host.wait(lambda: retries.append("close") or True, detail="test")
    assert retries == ["close"] and api.calls.count("wake") == 1
