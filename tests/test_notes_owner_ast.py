"""Compatibility coverage for the existing root-owned Notes attachment contract."""
import ast
from pathlib import Path
from types import SimpleNamespace
import pytest
from test_notes_recovery_controls import FakeTk, FakeWarning, InjectedFailure


def attached_owner(*, corrupt=False, surface_failure=False, join_allowed=True,
                   destroy_failure=False):
    source = Path(__file__).resolve().parents[1] / "src/gui/notes_owner.py"
    cls = next(node for node in ast.parse(source.read_text(encoding="utf-8-sig")).body
               if isinstance(node, ast.ClassDef) and node.name == "NotesOwner")
    tk = FakeTk()
    state = SimpleNamespace(writers=[], surfaces=[], unregister=[], join_allowed=join_allowed)

    class Content:
        def __init__(self, directory):
            self.directory = directory
        def load(self):
            if corrupt:
                raise ValueError("Original Notes document requires recovery")
            return {"fixture": "validated"}
        def save(self, document):
            raise AssertionError("This AST-only compatibility test cannot write Notes")

    class Metadata(Content):
        def load(self):
            return {"fixture": "metadata"}

    class RecoveryStore:
        def __init__(self, directory):
            self.directory = directory
        def save(self, snapshot):
            raise AssertionError("AST compatibility test does not persist recovery snapshots")
        def discover(self):
            return []

    class Writer:
        def __init__(self, save, *, metadata_save, recovery_save=None):
            self.closed = False
            self.close_calls = 0
            self.recovery = None
            state.writers.append(self)
        def close(self):
            self.close_calls += 1
            self.closed = state.join_allowed
            return self.closed

    class Controller:
        def __init__(self, document, writer, schedule, cancel, clock, *, metadata):
            self.writer = writer

    class Surface:
        def __init__(self, root, controller, bridge):
            self.window = tk.Toplevel(root)
            self._closing = False
            state.surfaces.append(self)
            if surface_failure:
                raise RuntimeError("Surface construction failed")
        def close(self):
            return True

    if destroy_failure:
        tk.fail_once("destroy.before")
    ns = {"tk": tk, "time": SimpleNamespace(monotonic=lambda: 0),
          "Path": Path, "RecoverySnapshotStore": RecoveryStore,
          "NativeWarning": FakeWarning, "NotesStore": Content,
          "NotesMetadataStore": Metadata, "NotesWriter": Writer,
          "NotesController": Controller, "StickyNotes": Surface}
    exec(compile(ast.Module(body=[cls], type_ignores=[]), str(source), "exec"), ns)
    root = SimpleNamespace(after=lambda *args: None, after_cancel=lambda *args: None)
    bridge = SimpleNamespace(unregister=lambda item: state.unregister.append(item))
    owner = ns["NotesOwner"].attach(root, bridge, "unused-isolated-directory")
    assert Path(owner.attach.__func__.__code__.co_filename).resolve() == source
    return owner, root, bridge, tk, state


@pytest.mark.parametrize("surface_failure", [False, True])
def test_root_attach_remains_singleton_even_after_failed_initialization(surface_failure):
    owner, root, bridge, tk, state = attached_owner(surface_failure=surface_failure)
    assert root._notes_owner is owner
    assert owner.attach(root, bridge, "same-owned-directory") is owner
    assert len(state.writers) == 1
    assert owner.ready is not surface_failure
    if surface_failure:
        assert state.writers[0].closed
        assert owner.writer is None and owner.surface is None
        assert not any(window.alive for window in tk.windows)


def test_corrupt_load_stays_quarantined_without_allocating_a_writer():
    owner, root, bridge, tk, state = attached_owner(corrupt=True)
    assert not owner.ready
    assert "requires recovery" in owner.failure
    assert state.writers == [] and state.surfaces == []
    assert owner.attach(root, bridge, "same") is owner
    assert owner.close() is True


def test_partial_surface_destroy_failure_retains_resources_for_retry():
    owner, root, bridge, tk, state = attached_owner(surface_failure=True, destroy_failure=True)
    assert not owner.ready and "cleanup incomplete" in owner.failure
    surface, writer = owner.surface, owner.writer
    assert surface.window.alive and not writer.closed
    assert owner.attach(root, bridge, "same") is owner and len(state.writers) == 1
    assert owner.close() is True
    assert not surface.window.alive and writer.closed
    assert owner.surface is None and owner.writer is None and owner.controller is None


def test_unconfirmed_partial_writer_close_retains_recovery_controls():
    owner, root, bridge, tk, state = attached_owner(surface_failure=True, join_allowed=False)
    writer = owner.writer
    assert writer is state.writers[0] and not writer.closed
    owner.show_recovery(lambda: None)
    recovery, retry_button = owner.recovery, owner.retry_button
    with pytest.raises(RuntimeError, match="writer still active"):
        owner.close()
    assert owner.writer is writer and not writer.closed
    assert owner.recovery is recovery and recovery.alive
    assert owner.retry_button is retry_button
    state.join_allowed = True
    assert owner.close() is True
    assert writer.closed and len(state.writers) == 1
    assert owner.recovery is None and not recovery.alive
