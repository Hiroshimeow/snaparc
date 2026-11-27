"""Recovery-control lifecycle tests: execute the real class AST without Tk or I/O."""
import ast
from pathlib import Path
from types import SimpleNamespace
import pytest


class InjectedFailure(RuntimeError):
    pass


class FakeWindow:
    def __init__(self, tk):
        self.tk = tk
        self.alive = True
        self.children = []
        self.protocols = {}
        self.destroy_calls = 0

    def title(self, value):
        self.tk.trip("title")

    def protocol(self, name, command):
        self.tk.trip("protocol")
        self.protocols[name] = command

    def deiconify(self):
        assert self.alive
        self.tk.trip("deiconify")

    def lift(self):
        assert self.alive
        self.tk.trip("lift")

    def winfo_exists(self):
        self.tk.trip("window.exists")
        return self.alive

    def destroy(self):
        self.destroy_calls += 1
        if not self.alive:
            raise InjectedFailure("destroy called on a dead recovery window")
        self.tk.trip("destroy.before")
        if self.tk.destroy_noop:
            return
        self.alive = False
        for child in self.children:
            child.alive = False
        self.tk.trip("destroy.after")


class FakeWidget:
    def __init__(self, tk, window, kind, **options):
        self.tk, self.window, self.kind = tk, window, kind
        self.options = options
        self.alive = True
        self.packed = False
        window.children.append(self)

    def pack(self, **options):
        self.tk.trip(self.kind + ".pack")
        self.packed = True

    def configure(self, **options):
        if not self.alive or not self.window.alive:
            raise InjectedFailure("configure called on a dead recovery button")
        self.tk.trip("configure")
        self.options.update(options)

    def winfo_exists(self):
        self.tk.trip(self.kind + ".exists")
        return self.alive and self.window.alive

    def invoke(self):
        assert self.alive and self.window.alive and self.packed
        return self.options["command"]()


class FakeTk:
    def __init__(self):
        self.failures = {}
        self.windows = []
        self.destroy_noop = False

    def fail_once(self, stage):
        self.failures[stage] = self.failures.get(stage, 0) + 1

    def trip(self, stage):
        if self.failures.get(stage, 0):
            self.failures[stage] -= 1
            raise InjectedFailure(stage)

    def Toplevel(self, root):
        self.trip("Toplevel")
        window = FakeWindow(self)
        self.windows.append(window)
        return window

    def Label(self, window, **options):
        self.trip("Label")
        return FakeWidget(self, window, "Label", **options)

    def Button(self, window, **options):
        self.trip("Button")
        return FakeWidget(self, window, "Button", **options)


class FakeWarning:
    def __init__(self):
        self.closed = 0

    def close(self):
        self.closed += 1

    def publish(self, text):
        pass


def make_owner():
    source = Path(__file__).resolve().parents[1] / "src/gui/notes_owner.py"
    tree = ast.parse(source.read_text(encoding="utf-8-sig"))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == "NotesOwner")
    tk = FakeTk()
    ns = {"tk": tk, "NativeWarning": FakeWarning}
    exec(compile(ast.Module(body=[cls], type_ignores=[]), str(source), "exec"), ns)
    owner = ns["NotesOwner"](SimpleNamespace(), SimpleNamespace())
    assert Path(owner.show_recovery.__code__.co_filename).resolve() == source
    return owner, tk


def assert_usable(owner, tk, expected_callback):
    window = owner.recovery
    assert window is not None and window.alive
    assert [item for item in tk.windows if item.alive] == [window]
    labels = [child for child in window.children
              if child.kind == "Label" and child.alive and child.packed]
    assert len(labels) == 1
    assert owner.retry_button is not None and owner.retry_button.packed
    assert owner.retry_button.options["command"] is expected_callback
    assert "WM_DELETE_WINDOW" in window.protocols
    window.protocols["WM_DELETE_WINDOW"]()
    assert window.alive


@pytest.mark.parametrize("stage", [
    "Toplevel", "title", "Label", "Label.pack", "Button", "Button.pack",
    "protocol", "deiconify", "lift",
])
def test_failed_control_construction_can_retry_without_orphans(stage):
    owner, tk = make_owner()
    callback = lambda: "retry"
    tk.fail_once(stage)
    with pytest.raises(InjectedFailure, match=stage):
        owner.show_recovery(callback)
    owner.show_recovery(callback)
    assert_usable(owner, tk, callback)
    assert owner.retry_button.invoke() == "retry"
    assert owner.close() is True
    assert not any(window.alive for window in tk.windows)


def test_partial_control_cleanup_failure_keeps_its_owner_before_retry():
    owner, tk = make_owner()
    tk.fail_once("Label")
    with pytest.raises(InjectedFailure):
        owner.show_recovery(lambda: None)
    partial = owner.recovery
    assert partial is not None and partial.alive
    tk.fail_once("destroy.before")
    with pytest.raises(InjectedFailure, match="destroy.before"):
        owner.show_recovery(lambda: None)
    assert owner.recovery is partial and partial.alive
    assert len(tk.windows) == 1
    callback = lambda: "retried"
    owner.show_recovery(callback)
    assert not partial.alive
    assert_usable(owner, tk, callback)


def test_partial_control_noop_destroy_does_not_allocate_another_window():
    owner, tk = make_owner()
    tk.fail_once("Button.pack")
    with pytest.raises(InjectedFailure):
        owner.show_recovery(lambda: None)
    partial = owner.recovery
    tk.destroy_noop = True
    completed = False
    try:
        owner.show_recovery(lambda: None)
        completed = True
    except RuntimeError:
        pass
    assert not completed
    assert owner.recovery is partial and partial.alive
    assert len(tk.windows) == 1


def test_close_does_not_claim_success_for_a_live_recovery_window():
    owner, tk = make_owner()
    owner.show_recovery(lambda: None)
    window = owner.recovery
    tk.destroy_noop = True
    result = None
    try:
        result = owner.close()
    except RuntimeError:
        pass
    assert result is not True
    assert owner.recovery is window and window.alive
    tk.destroy_noop = False
    assert owner.close() is True
    assert owner.recovery is None and owner.retry_button is None
    assert not window.alive


def test_destroy_error_before_destruction_keeps_retryable_ownership():
    owner, tk = make_owner()
    owner.show_recovery(lambda: None)
    window = owner.recovery
    tk.fail_once("destroy.before")
    with pytest.raises(InjectedFailure):
        owner.close()
    assert owner.recovery is window and window.alive
    assert owner.close() is True
    assert owner.recovery is None and not window.alive


def test_destroy_error_after_destruction_is_reconciled_before_retry():
    owner, tk = make_owner()
    owner.show_recovery(lambda: None)
    window = owner.recovery
    tk.fail_once("destroy.after")
    with pytest.raises(InjectedFailure):
        owner.close()
    assert owner.recovery is window and not window.alive
    assert owner.close() is True
    assert window.destroy_calls == 1
    assert owner.recovery is None and owner.retry_button is None


@pytest.mark.parametrize("destroyed", ["window", "button"])
def test_externally_destroyed_controls_are_replaced_without_orphans(destroyed):
    owner, tk = make_owner()
    owner.show_recovery(lambda: None)
    window = owner.recovery
    if destroyed == "window":
        window.destroy()
    else:
        owner.retry_button.alive = False
    callback = lambda: "new"
    owner.show_recovery(callback)
    assert not window.alive
    assert_usable(owner, tk, callback)


def test_repeated_show_updates_only_the_existing_action():
    owner, tk = make_owner()
    owner.show_recovery(lambda: "old")
    window, button = owner.recovery, owner.retry_button
    callback = lambda: "new"
    owner.show_recovery(callback)
    assert owner.recovery is window and owner.retry_button is button
    assert_usable(owner, tk, callback)
    assert button.invoke() == "new"


def test_failed_surface_close_keeps_action_and_warning_owned():
    owner, tk = make_owner()
    owner.ready = True
    owner.surface = SimpleNamespace(close=lambda: False)
    owner.show_recovery(lambda: None)
    window, button = owner.recovery, owner.retry_button
    assert owner.close() is False
    assert owner.recovery is window and window.alive
    assert owner.retry_button is button
    assert owner.warning.closed == 0


def test_unknown_window_liveness_does_not_clear_owner():
    owner, tk = make_owner()
    owner.show_recovery(lambda: None)
    window, button = owner.recovery, owner.retry_button
    tk.fail_once("window.exists")
    with pytest.raises(InjectedFailure):
        owner.close()
    assert owner.recovery is window and owner.retry_button is button
    assert window.alive
