"""Owned native recovery integration with fake non-Notes application subsystems."""
import ast
import ctypes
import os
from pathlib import Path
from types import SimpleNamespace
import threading
import traceback as traceback_tools
import tkinter as tk

import pytest

from src.gui.notes_owner import NotesOwner
from src.core.notes_store import NotesStore
from src.gui.native_notes_recovery import NativeNotesRecovery, _Win32


class StartupFailure(RuntimeError):
    pass


def _unexpected_native_fallback():
    raise AssertionError("A working Tcl event route must not open native fallback")


def test_native_owned_retry_closes_after_failed_startup_and_preserves_error(tmp_path, monkeypatch):
    source = Path(__file__).resolve().parents[2] / "main.py"
    cls = next(node for node in ast.parse(source.read_text(encoding="utf-8-sig")).body
               if isinstance(node, ast.ClassDef) and node.name == "ScreenshotApp")
    names = {"run", "on_exit", "_close_notes", "_request_notes_exit", "_wait_for_notes_exit", "_retry_native_notes_close"}
    methods = [node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {node.name for node in methods} == names
    ns = {"sys": SimpleNamespace(argv=["owned-native-recovery"]), "os": os,
          "BASE_DIR": str(tmp_path), "NotesOwner": NotesOwner, "FLOAT_WINDOW_LIST": [],
          "NativeNotesRecovery": _unexpected_native_fallback}
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(source), "exec"), ns)

    calls, subscribers, save_attempts, retries, waits = [], {}, [], [], []
    original_error = StartupFailure("controlled startup failure before tray startup")
    def start():
        calls.append("bridge.start")
        raise original_error
    bridge = SimpleNamespace(
        register=lambda key, callback, **kwargs: subscribers.update({key: callback}),
        unregister=lambda key: subscribers.pop(key, None),
        start=start, stop=lambda: calls.append("bridge.stop") or True,
    )
    root = tk.Tk()
    root.withdraw()
    root._corner_bridge = bridge
    owner = None
    destroyed = [False]
    timer = [None]
    real_destroy = root.destroy
    try:
        directory = tmp_path / "data" / "sticky_notes"
        owner = NotesOwner.attach(root, bridge, directory)
        assert owner.ready and owner.writer is not None
        writer = owner.writer
        owner.surface.editor.insert("1.0", "owned native recovery sample")
        app_type = type("OwnedNotesTestApp", (), {name: ns[name] for name in names})
        app = app_type()
        app.__dict__.update(
            root=root, restart_requested=False,
            icon=SimpleNamespace(run_detached=lambda: calls.append("tray.start"),
                                 stop=lambda: calls.append("tray.stop")),
            animator=SimpleNamespace(stop_animation=lambda: calls.append("animator.stop")),
            input_handler=SimpleNamespace(stop_mouse_listener=lambda: calls.append("input.stop")),
            hotkey_manager=SimpleNamespace(stop=lambda: calls.append("hotkey.stop")),
            _capture_stop=SimpleNamespace(set=lambda: calls.append("capture.stop")),
            _capture_queue=SimpleNamespace(put=lambda value: calls.append("capture.finish")),
            _capture_worker=None, screenshot_chat_module=None,
            _cleanup_temp_files=lambda: calls.append("temp.cleanup"),
        )
        assert Path(app.run.__func__.__code__.co_filename).resolve() == source
        real_save = writer._content.save
        real_wait = root.wait_window

        def save_with_first_failure(document):
            save_attempts.append(threading.get_ident())
            if len(save_attempts) == 1:
                raise OSError("controlled first write failure in owned temporary Notes storage")
            return real_save(document)

        def explicit_owned_retry():
            timer[0] = None
            retries.append({
                "thread": threading.get_ident(),
                "one_failed_save": len(save_attempts) == 1,
                "dirty": owner.controller.dirty,
                "admission_open": not owner.controller.closed,
                "same_owner": root._notes_owner is owner and app._sticky_notes is owner,
                "same_writer": owner.writer is writer,
            })
            owner.retry_button.invoke()

        def observed_wait(window):
            waits.append(window is owner.recovery and window.winfo_exists())
            # The sole explicit action is invocation of this child's Retry
            # button after the real Tcl wait starts processing events.
            timer[0] = root.after_idle(explicit_owned_retry)
            return real_wait(window)

        def observed_destroy():
            assert owner.surface.closed and not writer._thread.is_alive()
            real_destroy()
            destroyed[0] = True

        # Mapping patches preserve inherited method absence on undo; no
        # instance-bound-method restoration cycle is introduced by this test.
        with monkeypatch.context() as patch:
            assert "wait_window" not in root.__dict__ and "destroy" not in root.__dict__
            patch.setitem(root.__dict__, "wait_window", observed_wait)
            patch.setitem(root.__dict__, "destroy", observed_destroy)
            patch.setitem(writer._content.__dict__, "save", save_with_first_failure)
            caught_original = False
            try:
                app.run()
            except StartupFailure as error:
                caught_original = error is original_error
                frames = []
                tb = error.__traceback__
                while tb:
                    frames.append(tb.tb_frame.f_code.co_name)
                    tb = tb.tb_next
                assert caught_original and "start" in frames
                assert error.__cause__ is None
            finally:
                # The fixture owns this synthetic exception. Release completed
                # frame locals on the Tk owner thread after inspecting them;
                # retaining a pytest ExceptionInfo would retain the real root.
                traceback_tools.clear_frames(original_error.__traceback__)
                original_error.__traceback__ = None
                original_error.__context__ = None
                original_error.__cause__ = None
            assert caught_original
            assert waits == [True]
            assert len(retries) == 1
            assert retries[0] == {
                "thread": owner.controller.owner, "one_failed_save": True,
                "dirty": True, "admission_open": True, "same_owner": True, "same_writer": True,
            }
            assert len(save_attempts) == 2
            assert getattr(app, "_exit_authorized", False)
            assert owner.surface.closed and owner.controller.closed
            assert owner.recovery is None and owner.retry_button is None
            assert not writer._thread.is_alive() and not subscribers
            assert "tray.start" not in calls
            assert destroyed[0]
            assert NotesStore(directory).load()["draft"]["text"] == "owned native recovery sample"
        assert "wait_window" not in root.__dict__ and "destroy" not in root.__dict__
    finally:
        if timer[0] is not None and not destroyed[0]:
            root.after_cancel(timer[0])
        if owner is not None:
            assert owner.close()
            assert root._notes_owner is owner
            del root._notes_owner
        if not destroyed[0]:
            real_destroy()



class _OneOwnedRetryAPI(_Win32):
    """Real Win32 backend; post one test notification to its own Retry control."""
    def __init__(self):
        super().__init__()
        from ctypes import wintypes as W
        self.u.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
        self.u.PostMessageW.restype = W.BOOL
        self.host = self.text_control = self.button = None
        self.registration = None
        self.handles = []
        self.post_count = self.retry_dispatch_count = self.unregister_count = 0
        self.in_dispatch = False
        self.owner_thread = threading.get_ident()

    def create_host(self, registration):
        value = super().create_host(registration)
        self.host = value
        self.registration = registration
        self.handles.append(value)
        return value

    def create_text(self, hwnd, text):
        value = super().create_text(hwnd, text)
        self.text_control = value
        self.handles.append(value)
        return value

    def create_button(self, hwnd, control_id):
        value = super().create_button(hwnd, control_id)
        self.button = value
        self.handles.append(value)
        return value

    def get_message(self, hwnd):
        assert threading.get_ident() == self.owner_thread
        assert hwnd == self.host and self.owned(hwnd, self.registration)
        if self.post_count == 0:
            assert self.button and self.children_owned(self.host, self.text_control, self.button)
            assert all(self.is_window(handle) for handle in self.handles)
            assert self.u.IsWindowEnabled(self.button)
            # Test-generated BN_CLICKED notification; no mouse/keyboard/focus
            # action and no broadcast or foreign HWND. Production still reads
            # and dispatches this through its actual GetMessageW loop.
            ok = self.u.PostMessageW(
                self.host, NativeNotesRecovery.WM_COMMAND,
                NativeNotesRecovery.RETRY_ID, self.button)
            if not ok:
                raise self.error("PostMessageW owned Retry notification")
            self.post_count += 1
        return super().get_message(hwnd)

    def dispatch(self, message):
        if (message.hWnd == self.host
                and message.message == NativeNotesRecovery.WM_COMMAND
                and (int(message.wParam) & 0xFFFF) == NativeNotesRecovery.RETRY_ID
                and int(message.lParam) == self.button):
            self.retry_dispatch_count += 1
        self.in_dispatch = True
        try:
            return super().dispatch(message)
        finally:
            self.in_dispatch = False

    def unregister(self, registration):
        result = super().unregister(registration)
        self.unregister_count += 1
        if self.registration is registration:
            self.registration = None
        return result


def test_native_owned_retry_uses_win32_after_tcl_wait_fails(tmp_path, monkeypatch):
    source = Path(__file__).resolve().parents[2] / "main.py"
    cls = next(node for node in ast.parse(source.read_text(encoding="utf-8-sig")).body
               if isinstance(node, ast.ClassDef) and node.name == "ScreenshotApp")
    names = {"run", "on_exit", "_close_notes", "_request_notes_exit", "_wait_for_notes_exit", "_retry_native_notes_close"}
    methods = [node for node in cls.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {node.name for node in methods} == names
    ns = {"sys": SimpleNamespace(argv=["owned-native-recovery"]), "os": os,
          "BASE_DIR": str(tmp_path), "NotesOwner": NotesOwner, "FLOAT_WINDOW_LIST": [],
          "NativeNotesRecovery": _unexpected_native_fallback}
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(source), "exec"), ns)

    calls, subscribers, save_attempts, retries, waits = [], {}, [], [], []
    native_hosts = []
    quit_calls = []
    original_error = StartupFailure("controlled startup failure before tray startup")
    quit_error = tk.TclError("controlled unavailable Tcl quit route")
    def start():
        calls.append("bridge.start")
        raise original_error
    bridge = SimpleNamespace(
        register=lambda key, callback, **kwargs: subscribers.update({key: callback}),
        unregister=lambda key: subscribers.pop(key, None),
        start=start, stop=lambda: calls.append("bridge.stop") or True,
    )
    root = tk.Tk()
    root.withdraw()
    root._corner_bridge = bridge
    owner = None
    destroyed = [False]
    timer = [None]
    real_destroy = root.destroy
    try:
        directory = tmp_path / "data" / "sticky_notes"
        owner = NotesOwner.attach(root, bridge, directory)
        assert owner.ready and owner.writer is not None
        writer = owner.writer
        owner.surface.editor.insert("1.0", "owned native recovery sample")
        app_type = type("OwnedNotesTestApp", (), {name: ns[name] for name in names})
        app = app_type()
        app.__dict__.update(
            root=root, restart_requested=False,
            icon=SimpleNamespace(run_detached=lambda: calls.append("tray.start"),
                                 stop=lambda: calls.append("tray.stop")),
            animator=SimpleNamespace(stop_animation=lambda: calls.append("animator.stop")),
            input_handler=SimpleNamespace(stop_mouse_listener=lambda: calls.append("input.stop")),
            hotkey_manager=SimpleNamespace(stop=lambda: calls.append("hotkey.stop")),
            _capture_stop=SimpleNamespace(set=lambda: calls.append("capture.stop")),
            _capture_queue=SimpleNamespace(put=lambda value: calls.append("capture.finish")),
            _capture_worker=None, screenshot_chat_module=None,
            _cleanup_temp_files=lambda: calls.append("temp.cleanup"),
        )
        assert Path(app.run.__func__.__code__.co_filename).resolve() == source
        real_save = writer._content.save
        real_wait = root.wait_window

        def save_with_first_failure(document):
            save_attempts.append(threading.get_ident())
            if len(save_attempts) == 1:
                raise OSError("controlled first write failure in owned temporary Notes storage")
            return real_save(document)

        def observed_native_retry(self):
            host = native_hosts[0]
            assert not host.api.in_dispatch
            assert host.api.retry_dispatch_count == 1
            assert not getattr(self, "_exit_authorized", False)
            retries.append({
                "thread": threading.get_ident(),
                "one_failed_save": len(save_attempts) == 1,
                "dirty": owner.controller.dirty,
                "admission_open": not owner.controller.closed,
                "same_owner": root._notes_owner is owner and app._sticky_notes is owner,
                "same_writer": owner.writer is writer,
            })
            return original_native_retry(self)

        original_native_retry = app_type._retry_native_notes_close

        def native_factory():
            assert not native_hosts
            host = NativeNotesRecovery(api=_OneOwnedRetryAPI())
            native_hosts.append(host)
            return host

        ns["NativeNotesRecovery"] = native_factory

        def observed_wait(window):
            waits.append(window is owner.recovery and window.winfo_exists())
            # Only the event route fails. Other Tcl/Notes operations remain
            # usable, so a real native Retry can safely finish the pending save.
            raise tk.TclError("controlled unavailable Tcl wait route")

        def observed_quit_failure():
            assert owner.surface.closed and owner.controller.closed
            assert not writer._thread.is_alive()
            assert len(native_hosts) == 1 and native_hosts[0].closed
            assert native_hosts[0].notes_close_verified
            assert app._notes_native_recovery is None
            quit_calls.append(threading.get_ident())
            raise quit_error

        def observed_destroy():
            assert owner.surface.closed and not writer._thread.is_alive()
            assert len(native_hosts) == 1 and native_hosts[0].closed
            assert native_hosts[0].notes_close_verified
            assert quit_calls == [owner.controller.owner]
            real_destroy()
            destroyed[0] = True

        # Mapping patches preserve inherited method absence on undo; no
        # instance-bound-method restoration cycle is introduced by this test.
        with monkeypatch.context() as patch:
            assert "wait_window" not in root.__dict__ and "destroy" not in root.__dict__
            assert "quit" not in root.__dict__
            patch.setitem(root.__dict__, "wait_window", observed_wait)
            patch.setitem(root.__dict__, "destroy", observed_destroy)
            patch.setitem(root.__dict__, "quit", observed_quit_failure)
            patch.setitem(writer._content.__dict__, "save", save_with_first_failure)
            # Class-level descriptor restoration does not create an instance
            # bound-method cycle; the original method remains the verifier.
            patch.setattr(app_type, "_retry_native_notes_close", observed_native_retry)
            caught_original = False
            try:
                app.run()
            except StartupFailure as error:
                caught_original = error is original_error
                frames = []
                tb = error.__traceback__
                while tb:
                    frames.append(tb.tb_frame.f_code.co_name)
                    tb = tb.tb_next
                assert caught_original and "start" in frames
                if error.__cause__ is not quit_error:
                    traceback_tools.print_exception(error)
                assert error.__cause__ is quit_error
            finally:
                # The fixture owns this synthetic exception. Release completed
                # frame locals on the Tk owner thread after inspecting them;
                # retaining a pytest ExceptionInfo would retain the real root.
                for owned_error in (original_error, quit_error):
                    traceback_tools.clear_frames(owned_error.__traceback__)
                    owned_error.__traceback__ = None
                    owned_error.__context__ = None
                    owned_error.__cause__ = None
            assert caught_original
            assert waits == [True]
            assert len(retries) == 1
            assert retries[0] == {
                "thread": owner.controller.owner, "one_failed_save": True,
                "dirty": True, "admission_open": True, "same_owner": True, "same_writer": True,
            }
            assert len(native_hosts) == 1
            host = native_hosts[0]
            assert host.closed and host.notes_close_verified
            assert host.registration is None and host.hwnd is None
            assert host.api.post_count == host.api.retry_dispatch_count == 1
            assert host.api.unregister_count == 1 and not host.api.in_dispatch
            assert host.api.registration is None
            assert all(not host.api.is_window(handle) for handle in host.api.handles)
            assert app._notes_native_recovery is None
            assert len(save_attempts) == 2
            assert getattr(app, "_exit_authorized", False)
            assert owner.surface.closed and owner.controller.closed
            assert owner.recovery is None and owner.retry_button is None
            assert not writer._thread.is_alive() and not subscribers
            assert "tray.start" not in calls
            assert destroyed[0]
            assert quit_calls == [owner.controller.owner]
            assert NotesStore(directory).load()["draft"]["text"] == "owned native recovery sample"
        assert "wait_window" not in root.__dict__ and "destroy" not in root.__dict__
        assert "quit" not in root.__dict__
    finally:
        # Release the fixture factory from the compiled methods namespace before
        # leaving the test; it must not retain a native host or the real root.
        ns.pop("NativeNotesRecovery", None)
        for host in native_hosts:
            if host.hwnd and host.api.is_window(host.hwnd):
                assert host.registration is not None
                assert host.api.owned(host.hwnd, host.registration)
                host.api.destroy(host.hwnd)
            if host.registration is not None:
                host.api.unregister(host.registration)
                host.registration = None
        if timer[0] is not None and not destroyed[0]:
            root.after_cancel(timer[0])
        if owner is not None:
            assert owner.close()
            assert root._notes_owner is owner
            del root._notes_owner
        if not destroyed[0]:
            real_destroy()
