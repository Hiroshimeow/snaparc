"""Offline tests of actual on_exit: quit, root destruction and truthful outcome."""
import traceback
from types import SimpleNamespace

import pytest

from test_notes_run_recovery import app_fixture, StartupFailure


def ready():
    app, root, notes, calls, original, _ = app_fixture(allowed=True)
    app._sticky_notes = notes
    return app, root, notes, calls, original


@pytest.mark.parametrize("failure", [RuntimeError("quit failed"), KeyboardInterrupt(), SystemExit(3)])
def test_quit_failure_still_attempts_destroy_and_is_not_reported_as_success(failure, capsys):
    app, root, notes, calls, _ = ready()
    def quit_failure():
        calls.append("quit.failure")
        raise failure
    root.quit = quit_failure
    with pytest.raises(type(failure)) as caught:
        app.on_exit(None, None)
    assert caught.value is failure
    assert notes.closed and root.destroy_calls == 1
    assert "Application exited." not in capsys.readouterr().out
    assert calls.index("notes.close") < calls.index("quit.failure") < calls.index("root.destroy")


def test_destroy_failure_propagates_after_notes_verified_closed(capsys):
    app, root, notes, calls, _ = ready()
    failure = RuntimeError("root destroy failed")
    attempts = []
    def failed_destroy():
        attempts.append("destroy")
        raise failure
    root.destroy = failed_destroy
    with pytest.raises(RuntimeError) as caught:
        app.on_exit(None, None)
    assert caught.value is failure and attempts == ["destroy"]
    assert notes.closed and notes.close_calls == 1
    assert "notes.show" not in calls and "Application exited." not in capsys.readouterr().out


@pytest.mark.parametrize("returned", [None, False, True])
def test_destroy_return_value_cannot_replace_live_widget_evidence(returned, capsys):
    app, root, notes, calls, _ = ready()
    attempts = []
    def noop_destroy():
        attempts.append("destroy")
        return returned
    root.destroy = noop_destroy
    with pytest.raises(RuntimeError, match="Root destruction"):
        app.on_exit(None, None)
    assert notes.closed and root.destroy_calls == 0 and attempts == ["destroy"]
    assert "Application exited." not in capsys.readouterr().out


@pytest.mark.parametrize("unknown", [None, False, 0, [], "unrecognized"])
def test_unknown_root_query_cannot_be_interpreted_as_destroyed(unknown, capsys):
    app, root, notes, calls, _ = ready()
    queries = []
    def query(*args):
        queries.append(args)
        return unknown
    root.tk = SimpleNamespace(call=query)
    with pytest.raises(RuntimeError, match="Root destruction"):
        app.on_exit(None, None)
    assert queries == [("info", "commands", ".")]
    assert notes.closed and root.destroy_calls == 1
    assert "Application exited." not in capsys.readouterr().out


@pytest.mark.parametrize("empty", ["", ()])
def test_known_empty_widget_command_is_verified_after_destroy(empty, capsys):
    app, root, notes, calls, _ = ready()
    queries = []
    def query(*args):
        assert root.destroy_calls == 1 and notes.closed
        queries.append(args)
        return empty
    root.tk = SimpleNamespace(call=query)
    assert app.on_exit(None, None) is True
    assert queries == [("info", "commands", ".")]
    assert root.destroy_calls == 1 and "Application exited." in capsys.readouterr().out


def test_query_failure_is_visible_and_does_not_repeat_notes_close(capsys):
    app, root, notes, calls, _ = ready()
    failure = RuntimeError("Tcl command state unavailable")
    def query(*args):
        raise failure
    root.tk = SimpleNamespace(call=query)
    with pytest.raises(RuntimeError) as caught:
        app.on_exit(None, None)
    assert caught.value is failure
    assert notes.closed and notes.close_calls == 1 and root.destroy_calls == 1
    assert "notes.show" not in calls and "Application exited." not in capsys.readouterr().out


def test_unverified_notes_close_preserves_root_without_teardown_attempts():
    app, root, notes, calls, _ = ready()
    notes.allowed = False
    root.tk = SimpleNamespace(call=lambda *args: pytest.fail("No root query before Notes closure"))
    assert app.on_exit(None, None) is False
    assert not notes.closed and root.destroy_calls == 0 and "root.quit" not in calls


def test_startup_exception_and_traceback_remain_primary_after_quit_failure():
    app, root, notes, calls, original = ready()
    failure = RuntimeError("quit failed after startup")
    def quit_failure():
        raise failure
    root.quit = quit_failure
    with pytest.raises(StartupFailure) as caught:
        app.run()
    assert caught.value is original and caught.value.__cause__ is failure
    assert any(frame.name == "start" for frame in traceback.extract_tb(caught.tb))
    assert notes.closed and root.destroy_calls == 1
    assert "notes.show" not in calls


def test_startup_exception_keeps_both_quit_and_destroy_failures():
    app, root, notes, calls, original = ready()
    quit_error = RuntimeError("quit failure")
    destroy_error = RuntimeError("destroy failure")
    attempts = []
    def quit_failure():
        raise quit_error
    def destroy_failure():
        attempts.append("destroy")
        raise destroy_error
    root.quit, root.destroy = quit_failure, destroy_failure
    with pytest.raises(StartupFailure) as caught:
        app.run()
    assert caught.value is original
    assert caught.value.__cause__ is destroy_error
    assert destroy_error.__context__ is quit_error
    assert notes.closed and attempts == ["destroy"] and "notes.show" not in calls

def test_successful_native_fallback_does_not_retain_app_via_recovery_traceback():
    # Use only class-bound methods and no stored exceptions or owner backlinks.
    # Disable automatic cyclic collection for this reference-count check only;
    # no gc.collect or production GC policy change can hide a retained frame.
    import ast
    import gc
    import weakref
    from pathlib import Path
    source = Path(__file__).resolve().parents[1] / "main.py"
    tree = ast.parse(source.read_text(encoding="utf-8-sig"))
    app_node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "ScreenshotApp")
    method = next(n for n in app_node.body if isinstance(n, ast.FunctionDef)
                  and n.name == "_wait_for_notes_exit")

    class Notes:
        closed = False
        def show_recovery(self, retry):
            raise RuntimeError("Tk wait route unavailable")

    class Native:
        closed = True
        notes_close_verified = True
        def wait(self, retry, *, detail):
            assert detail and retry() is True
            return True

    def retry(self):
        self._sticky_notes.closed = True
        return True

    namespace = {"NativeNotesRecovery": Native}
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(source), "exec"), namespace)
    App = type("OwnedAppWithoutCycles", (), {
        "_wait_for_notes_exit": namespace["_wait_for_notes_exit"],
        "_retry_native_notes_close": retry,
    })
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        app = App()
        app._sticky_notes = Notes()
        reference = weakref.ref(app)
        app._wait_for_notes_exit()
        assert app._exit_authorized and app._sticky_notes.closed
        assert app._notes_native_recovery is None
        del app
        assert reference() is None, "Successful recovery retained the app through an exception frame"
    finally:
        if was_enabled:
            gc.enable()
