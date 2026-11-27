"""Run real application methods as AST; no Tk, tray, input, threads or Notes I/O."""
import ast
import os
from pathlib import Path
from types import MethodType, SimpleNamespace
import pytest


class StartupFailure(RuntimeError):
    pass


class RecoveryFailure(RuntimeError):
    pass


class BoundedProbeStop(BaseException):
    """Only prevents a broken baseline from spinning forever in this test."""


class OwnedWindow:
    def __init__(self):
        self.alive = True

    def winfo_exists(self):
        return self.alive


class Notes:
    def __init__(self, calls, allowed=False):
        self.calls = calls
        self.allowed = allowed
        self.closed = False
        self.close_calls = 0
        self.recovery = None
        self.retry = None
        self.created = []
        self.show_failure = None

    def close(self):
        self.close_calls += 1
        self.calls.append("notes.close")
        if not self.allowed:
            return False
        self.closed = True
        if self.recovery is not None:
            self.recovery.alive = False
            self.recovery = None
        return True

    def report_failure(self):
        self.calls.append("notes.report")

    def show_recovery(self, retry):
        self.calls.append("notes.show")
        if self.recovery is None or not self.recovery.alive:
            self.recovery = OwnedWindow()
            self.created.append(self.recovery)
        self.retry = retry
        if self.show_failure is not None:
            raise self.show_failure


class Root:
    def __init__(self, notes, calls, original, *, mode):
        self.notes, self.calls, self.original = notes, calls, original
        self.mode = mode
        self.actions = []
        self.mainloop_calls = 0
        self.wait_calls = 0
        self.destroy_calls = 0
        self._w = "."
        self.tk = SimpleNamespace(call=lambda *args: (".",) if self.destroy_calls == 0 else ())
        self.recovery_error = RecoveryFailure("recovery event route failed")
        self._notes_owner = notes

    def quit(self):
        self.calls.append("root.quit")

    def destroy(self):
        assert self.notes.closed, "Root destruction cannot precede safe Notes close"
        self.destroy_calls += 1
        self.calls.append("root.destroy")

    def mainloop(self):
        self.mainloop_calls += 1
        self.calls.append("mainloop")
        if self.mode == "original_then_recovery_error":
            if self.mainloop_calls == 1:
                raise self.original
            raise self.recovery_error
        if self.mode == "recovery_error":
            raise self.recovery_error
        if self.mode == "interrupt_initial":
            raise KeyboardInterrupt()
        if self.mode == "events":
            return self.drive(self.notes.recovery)
        if self.mainloop_calls > 4:
            raise BoundedProbeStop("Baseline repeated immediate mainloop returns")
        return None

    def wait_window(self, window):
        self.wait_calls += 1
        self.calls.append("wait_window")
        return self.drive(window)

    def drive(self, window):
        assert window is not None and window.alive
        while window.alive:
            if not self.actions:
                raise BoundedProbeStop("No explicit event remains; test cannot poll")
            action = self.actions.pop(0)
            if action == "interrupt":
                raise KeyboardInterrupt()
            if action == "wait_error":
                raise self.recovery_error
            if action == "live_return":
                return
            if action == "destroy_external":
                window.alive = False
                return
            action(window)


def app_fixture(*, startup=True, mode="recovery_error", allowed=False, warning_failures=0):
    source = Path(__file__).resolve().parents[1] / "main.py"
    tree = ast.parse(source.read_text(encoding="utf-8-sig"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "ScreenshotApp")
    wanted = {"run", "on_exit", "_close_notes", "_request_notes_exit", "_wait_for_notes_exit",
              "request_exit", "reset_app", "_retry_native_notes_close"}
    methods = [n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name in wanted]
    calls = []
    original = StartupFailure("original startup failure")
    notes = Notes(calls, allowed)
    root = Root(notes, calls, original, mode=mode)

    def start():
        calls.append("bridge.start")
        if startup:
            raise original
        return True

    root._corner_bridge = SimpleNamespace(start=start, stop=lambda: calls.append("bridge.stop") or True)
    warning_calls = []
    def warning_close():
        warning_calls.append("close")
        calls.append("warning.close")
        if len(warning_calls) <= warning_failures:
            raise RuntimeError("warning cleanup failure")

    def unavailable_native_route():
        raise OSError("This compatibility fixture disables the independent native route")

    ns = {"sys": SimpleNamespace(argv=["isolated-ast"]), "os": os, "BASE_DIR": str(source.parent),
          "NotesOwner": SimpleNamespace(attach=lambda *args: notes), "FLOAT_WINDOW_LIST": [],
          "NativeNotesRecovery": unavailable_native_route}
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(source), "exec"), ns)
    app = SimpleNamespace(
        root=root, restart_requested=False,
        icon=SimpleNamespace(run_detached=lambda: calls.append("tray.start"), stop=lambda: calls.append("tray.stop")),
        _corner_warning=SimpleNamespace(close=warning_close),
        animator=SimpleNamespace(stop_animation=lambda: calls.append("animator.stop")),
        input_handler=SimpleNamespace(stop_mouse_listener=lambda: calls.append("input.stop")),
        hotkey_manager=SimpleNamespace(stop=lambda: calls.append("hotkey.stop")),
        _capture_stop=SimpleNamespace(set=lambda: calls.append("capture.stop")),
        _capture_queue=SimpleNamespace(put=lambda value: calls.append("capture.finish")),
        _capture_worker=None, screenshot_chat_module=None,
        _cleanup_temp_files=lambda: calls.append("temp.cleanup"),
        _run_on_ui_thread=lambda callback: callback(),
    )
    for name in wanted:
        if name in ns:
            setattr(app, name, MethodType(ns[name], app))
    assert Path(app.run.__func__.__code__.co_filename).resolve() == source
    return app, root, notes, calls, original, warning_calls


def explicit_retry(notes, allowed, *, expected_close_calls=None):
    def action(window):
        assert notes.recovery is window
        if expected_close_calls is not None:
            assert notes.close_calls == expected_close_calls
        notes.allowed = allowed
        result = notes.retry()
        assert result is allowed
        assert window.alive is not allowed
    return action


def assert_not_torn_down(root, notes, calls):
    assert not notes.closed
    assert root.destroy_calls == 0
    assert not any(name in calls for name in ("bridge.stop", "tray.stop", "animator.stop", "input.stop"))


def test_startup_error_uses_owned_wait_then_preserves_original_traceback():
    app, root, notes, calls, original, _ = app_fixture()
    root.actions = [explicit_retry(notes, True, expected_close_calls=1)]
    with pytest.raises(StartupFailure) as caught:
        app.run()
    assert caught.value is original
    frames = []
    tb = caught.value.__traceback__
    while tb:
        frames.append(tb.tb_frame.f_code.co_name)
        tb = tb.tb_next
    assert "start" in frames
    assert notes.closed and root.destroy_calls == 1
    assert root.mainloop_calls == 0 and root.wait_calls == 1
    assert getattr(app, "_exit_authorized", False)


def test_immediate_mainloop_returns_do_not_poll_close():
    app, root, notes, calls, original, _ = app_fixture(startup=False, mode="returns")
    root.actions = ["destroy_external", explicit_retry(notes, True, expected_close_calls=1)]
    assert app.run() == "exit"
    assert root.mainloop_calls == 1 and root.wait_calls == 2
    assert len(notes.created) == 2
    assert notes.closed and root.destroy_calls == 1


def test_failed_explicit_retry_retains_same_owner_until_success():
    app, root, notes, calls, original, _ = app_fixture(mode="events")
    def failed(window):
        explicit_retry(notes, False, expected_close_calls=1)(window)
        assert_not_torn_down(root, notes, calls)
        assert not getattr(app, "_exit_authorized", False)
        assert root._notes_owner is notes
    root.actions = [failed, explicit_retry(notes, True, expected_close_calls=2)]
    with pytest.raises(StartupFailure) as caught:
        app.run()
    assert caught.value is original and notes.closed
    assert len(notes.created) == 1 and root.destroy_calls == 1


def test_keyboard_interrupt_in_recovery_does_not_trigger_an_automatic_close_retry():
    app, root, notes, calls, original, _ = app_fixture(mode="events")
    root.actions = ["interrupt", explicit_retry(notes, True, expected_close_calls=1)]
    with pytest.raises(StartupFailure) as caught:
        app.run()
    assert caught.value is original and notes.closed
    assert len(notes.created) == 1 and root.wait_calls == 2


def test_external_window_destruction_does_not_authorize_notes_exit():
    app, root, notes, calls, original, _ = app_fixture(mode="events")
    def check_and_retry(window):
        assert_not_torn_down(root, notes, calls)
        assert root._notes_owner is notes
        assert not getattr(app, "_exit_authorized", False)
        explicit_retry(notes, True, expected_close_calls=1)(window)
    root.actions = ["destroy_external", check_and_retry]
    with pytest.raises(StartupFailure) as caught:
        app.run()
    assert caught.value is original and len(notes.created) == 2
    assert notes.closed and root.destroy_calls == 1


def test_unusable_wait_preserves_primary_but_does_not_claim_safe_close():
    app, root, notes, calls, original, _ = app_fixture(mode="events")
    root.actions = ["wait_error"]
    with pytest.raises(StartupFailure) as caught:
        app.run()
    assert caught.value is original and caught.value.__cause__ is root.recovery_error
    assert_not_torn_down(root, notes, calls)
    assert notes.recovery.alive
    assert not getattr(app, "_exit_authorized", False)
    assert notes.close_calls == 1
    # This is failure propagation, not proof that an uncaught caller keeps the process alive.


def test_live_window_wait_return_is_rejected_once_without_polling():
    app, root, notes, calls, original, _ = app_fixture(mode="returns")
    root.actions = ["live_return"]
    with pytest.raises(StartupFailure) as caught:
        app.run()
    assert caught.value is original
    assert isinstance(caught.value.__cause__, RuntimeError)
    assert "window" in str(caught.value.__cause__).lower()
    assert_not_torn_down(root, notes, calls)
    assert root.wait_calls == 1 and notes.close_calls == 1


def test_recovery_construction_error_remains_secondary_and_retains_resources():
    app, root, notes, calls, original, _ = app_fixture()
    construction_error = RecoveryFailure("recovery construction failure")
    notes.show_failure = construction_error
    with pytest.raises(StartupFailure) as caught:
        app.run()
    assert caught.value is original and caught.value.__cause__ is construction_error
    assert_not_torn_down(root, notes, calls)
    assert notes.recovery is not None and notes.recovery.alive
    assert not getattr(app, "_exit_authorized", False)


def test_original_mainloop_failure_is_preserved_after_verified_recovery():
    app, root, notes, calls, original, _ = app_fixture(startup=False, mode="original_then_recovery_error")
    root.actions = [explicit_retry(notes, True, expected_close_calls=1)]
    with pytest.raises(StartupFailure) as caught:
        app.run()
    assert caught.value is original and notes.closed
    assert root.mainloop_calls == 1 and root.wait_calls == 1 and root.destroy_calls == 1


@pytest.mark.parametrize("mode", ["returns", "interrupt_initial"])
def test_normal_exit_and_initial_interrupt_keep_existing_cleanup_contract(mode):
    app, root, notes, calls, original, _ = app_fixture(startup=False, mode=mode, allowed=True)
    assert app.run() == "exit"
    assert notes.closed and root.destroy_calls == 1
    assert root.wait_calls == 0 and not notes.created
    assert calls.count("tray.start") == calls.count("tray.stop") == 1


@pytest.mark.parametrize("warning_failures", [0, 1, 2])
def test_warning_cleanup_failures_never_replace_startup_error(warning_failures):
    app, root, notes, calls, original, warning_calls = app_fixture(
        allowed=True, warning_failures=warning_failures)
    with pytest.raises(StartupFailure) as caught:
        app.run()
    assert caught.value is original
    assert notes.closed and root.destroy_calls == 1
    assert len(warning_calls) == min(warning_failures + 1, 2)
    assert root.wait_calls == 0


def test_explicit_restart_keeps_existing_return_contract():
    app, root, notes, calls, original, _ = app_fixture(startup=False, allowed=True)
    def mainloop():
        root.mainloop_calls += 1
        app.reset_app(None, None)
    root.mainloop = mainloop
    assert app.run() == "restart"
    assert notes.closed and root.destroy_calls == 1
    assert root.wait_calls == 0 and getattr(app, "_exit_authorized", False)
