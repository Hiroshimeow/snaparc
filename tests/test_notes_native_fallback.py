"""Exercise real main methods with failed Tk and an explicit native event route."""
import traceback

import pytest

from test_notes_run_recovery import (
    RecoveryFailure, StartupFailure, app_fixture, assert_not_torn_down,
)


class FakeNativeHost:
    def __init__(self, app, notes, calls):
        self.app, self.notes, self.calls = app, notes, calls
        self.closed = False
        self.notes_close_verified = False
        self.entered = False
        self.steps = ["retry_ok"]
        self.fail = None
        self.result = True
        self.force_closed = True
        self.force_verified = True
        self.callback_results = []
        self.before_cleanup = None

    def wait(self, retry, *, detail):
        self.entered = True
        self.calls.append("native.wait")
        assert detail
        assert self.app._notes_native_recovery is self
        assert not getattr(self.app, "_exit_authorized", False)
        assert self.notes.close_calls == 1
        if self.fail is not None:
            raise self.fail
        for step in self.steps:
            if step in ("close", "quit"):
                assert not self.closed
                assert not getattr(self.app, "_exit_authorized", False)
                continue
            self.notes.allowed = step == "retry_ok"
            result = retry()
            self.callback_results.append(result)
            assert result is self.notes.allowed
            assert not getattr(self.app, "_exit_authorized", False)
            assert not getattr(self.app, "_exit_pending", False)
            if result:
                self.notes_close_verified = self.force_verified
                if self.before_cleanup:
                    self.before_cleanup()
                self.closed = self.force_closed
                return self.result
        raise AssertionError("Fixture had no verified native cleanup event")


def prepared(*, failure="wait", startup=True, mode="recovery_error"):
    app, root, notes, calls, original, _ = app_fixture(startup=startup, mode=mode)
    if failure == "show":
        notes.show_failure = RecoveryFailure("Tk construction unavailable")
    elif failure == "wait":
        root.actions = ["wait_error"]
    elif failure == "return":
        root.actions = ["live_return"]
    elif failure == "missing":
        notes.show_recovery = lambda retry: None
    elif failure == "liveness":
        show = notes.show_recovery
        def bad_liveness(retry):
            show(retry)
            def unavailable():
                raise RecoveryFailure("Tk liveness unavailable")
            notes.recovery.winfo_exists = unavailable
        notes.show_recovery = bad_liveness
    else:
        raise AssertionError(failure)
    host = FakeNativeHost(app, notes, calls)
    app._wait_for_notes_exit.__func__.__globals__["NativeNotesRecovery"] = lambda: host
    return app, root, notes, calls, original, host


@pytest.mark.parametrize("failure", ["show", "wait", "return", "missing", "liveness"])
def test_failed_tk_route_retains_app_until_native_retry_and_preserves_startup_traceback(failure):
    app, root, notes, calls, original, host = prepared(failure=failure)
    host.steps = ["close", "quit", "retry_fail", "retry_ok"]
    with pytest.raises(StartupFailure) as caught:
        app.run()
    assert host.entered, "run escaped instead of entering an independently owned recovery route"
    assert caught.value is original
    assert any(frame.name == "start" for frame in traceback.extract_tb(caught.tb))
    assert host.callback_results == [False, True]
    assert host.closed and host.notes_close_verified and notes.closed
    assert app._exit_authorized and app._notes_native_recovery is None
    assert root.destroy_calls == 1
    assert calls.index("native.wait") < calls.index("bridge.stop")


@pytest.mark.parametrize("mode", ["immediate_returns", "interrupt_initial"])
def test_native_success_without_startup_error_returns_only_after_cleanup(mode):
    app, root, notes, calls, original, host = prepared(startup=False, mode=mode)
    assert app.run() == "exit"
    assert host.entered and host.closed and notes.closed and app._exit_authorized
    assert root.destroy_calls == 1


def test_native_close_verification_does_not_depend_on_failed_tk_quit():
    app, root, notes, calls, original, host = prepared()
    def bad_quit():
        calls.append("broken.root.quit")
        raise RecoveryFailure("Tk quit unavailable")
    root.quit = bad_quit
    def before_cleanup():
        assert "broken.root.quit" not in calls
        assert not getattr(app, "_exit_authorized", False)
        assert notes.closed
    host.before_cleanup = before_cleanup
    with pytest.raises(StartupFailure) as caught:
        app.run()
    assert caught.value is original
    assert host.entered and host.closed and notes.closed and app._exit_authorized
    # Ordinary final teardown may attempt quit, after the native owner has finished.
    assert calls.count("broken.root.quit") == 1


@pytest.mark.parametrize("field,value", [
    ("result", False), ("result", 1), ("force_closed", False), ("force_verified", False),
])
def test_native_contract_failure_does_not_authorize_application_exit(field, value):
    app, root, notes, calls, original, host = prepared()
    setattr(host, field, value)
    with pytest.raises(StartupFailure) as caught:
        app.run()
    assert host.entered
    assert caught.value is original
    assert not getattr(app, "_exit_authorized", False)
    assert app._notes_native_recovery is host
    assert root.destroy_calls == 0 and "bridge.stop" not in calls


def test_failure_of_both_event_routes_remains_explicit_and_owned_not_a_blocked_return():
    app, root, notes, calls, original, host = prepared()
    failure = OSError("native host unavailable")
    host.fail = failure
    with pytest.raises(StartupFailure) as caught:
        app.run()
    assert host.entered and app._notes_native_recovery is host
    assert caught.value is original
    assert caught.value.__cause__ is root.recovery_error
    assert root.recovery_error.__cause__ is failure
    assert_not_torn_down(root, notes, calls)
    # Exception propagation is not a claim that an uncaught production caller stays alive.


def test_native_cleanup_failure_does_not_grant_authority_after_notes_closed():
    app, root, notes, calls, original, host = prepared()
    failure = OSError("native class removal failed")
    def cleanup_failure():
        assert notes.closed
        assert not getattr(app, "_exit_authorized", False)
        raise failure
    host.before_cleanup = cleanup_failure
    with pytest.raises(StartupFailure) as caught:
        app.run()
    assert host.entered and notes.closed
    assert caught.value is original and root.recovery_error.__cause__ is failure
    assert not getattr(app, "_exit_authorized", False)
    assert app._notes_native_recovery is host
    assert root.destroy_calls == 0 and "bridge.stop" not in calls


def test_native_retry_has_reentrancy_guard_and_does_not_call_quit():
    app, root, notes, calls, original, host = prepared()
    app._sticky_notes = notes  # run normally assigns this through NotesOwner.attach.
    app._exit_pending = True
    assert app._retry_native_notes_close() is False
    assert notes.close_calls == 0
    app._exit_pending = False
    assert app._retry_native_notes_close() is False
    notes.allowed = True
    assert app._retry_native_notes_close() is True
    assert notes.closed and not getattr(app, "_exit_authorized", False)
    assert "root.quit" not in calls and not app._exit_pending


def test_native_retry_clears_admission_after_baseexception():
    app, root, notes, calls, original, host = prepared()
    def fail():
        raise KeyboardInterrupt()
    app._close_notes = fail
    with pytest.raises(KeyboardInterrupt):
        app._retry_native_notes_close()
    assert not app._exit_pending and not getattr(app, "_exit_authorized", False)


def test_valid_tk_route_never_creates_native_recovery_controls():
    app, root, notes, calls, original, _ = app_fixture(startup=False, mode="immediate_returns")
    from test_notes_run_recovery import explicit_retry
    root.actions = [explicit_retry(notes, True, expected_close_calls=1)]
    app._wait_for_notes_exit.__func__.__globals__["NativeNotesRecovery"] = (
        lambda: pytest.fail("A functioning Tk recovery route must remain unchanged"))
    assert app.run() == "exit"
    assert notes.closed and root.destroy_calls == 1
    assert not hasattr(app, "_notes_native_recovery")
