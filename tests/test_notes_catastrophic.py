import ast
import copy
import subprocess
import sys
from pathlib import Path
from types import MethodType, SimpleNamespace

import pytest

from src.core.notes_controller import NotesController
from src.core.notes_emergency import (
    CatastrophicNotesOutcome,
    RecoverySnapshotStore,
    attach_catastrophic_outcome,
    build_recovery_snapshot,
    contain_catastrophic_failure,
    find_catastrophic_outcome,
    pop_recovery_snapshot_argument,
)
from src.core.notes_metadata import NotesMetadataStore
from src.core.notes_store import NotesStore, NotesWriter
from src.gui.notes_owner import NotesOwner


ROOT = Path(__file__).resolve().parents[1]


class Clock:
    def __init__(self):
        self.now = 0
        self.jobs = {}
        self.seq = 0

    def schedule(self, milliseconds, callback):
        self.seq += 1
        self.jobs[self.seq] = callback
        return self.seq

    def cancel(self, job):
        self.jobs.pop(job, None)

    def time(self):
        return self.now


class Surface:
    def __init__(self, controller, *, text=None, error=None):
        self.controller = controller
        self.text = text
        self.error = error
        self.sync_calls = 0

    def alive(self):
        return True

    def _sync(self):
        self.sync_calls += 1
        if self.error is not None:
            raise self.error
        self.controller.edit(self.text)


def prepared_owner(tmp_path, *, editor_text=None, editor_error=None, slow=False):
    content = NotesStore(tmp_path)
    metadata = NotesMetadataStore(tmp_path)
    document, meta = content.load(), metadata.load()
    recovery = RecoverySnapshotStore(tmp_path)
    entered = None
    release = None

    save = content.save
    if slow:
        import threading
        entered, release = threading.Event(), threading.Event()

        def save(snapshot):
            entered.set()
            assert release.wait(5)
            content.save(snapshot)

    writer = NotesWriter(
        save,
        metadata_save=metadata.save,
        recovery_save=recovery.save,
    )
    clock = Clock()
    controller = NotesController(
        document,
        writer,
        clock.schedule,
        clock.cancel,
        clock.time,
        metadata=meta,
    )
    owner = NotesOwner(SimpleNamespace(), SimpleNamespace())
    owner.writer = writer
    owner.controller = controller
    owner.recovery_store = recovery
    owner.directory = Path(tmp_path)
    owner.surface = Surface(controller, text=editor_text, error=editor_error)
    owner.ready = True
    return owner, content, metadata, recovery, entered, release


def test_owner_captures_latest_editor_text_on_existing_writer_without_normal_ack(tmp_path):
    owner, content, metadata, recovery, _, _ = prepared_owner(
        tmp_path, editor_text="latest Tiếng Việt 🐉")
    try:
        outcome = owner.capture_catastrophic_snapshot(timeout=2)
        assert outcome.dirty and outcome.snapshot_verified and outcome.latest_verified
        assert outcome.safe_to_exit
        assert owner.surface.sync_calls == 1
        assert owner.controller.dirty, "Emergency persistence must not acknowledge notes.json"
        assert owner.writer.saved_revision == 0
        assert owner.writer.recovery.saved_revision == 1
        snapshot = recovery.load(outcome.snapshot_path)
        assert snapshot["content"]["draft"]["text"] == "latest Tiếng Việt 🐉"
        assert snapshot["latest_source"] == "editor"
        assert snapshot["content_revision"] == owner.controller.revision == 1
        assert not content.path.exists(), "Emergency persistence must not replace notes.json"
    finally:
        owner.writer.close()


def test_editor_sync_failure_records_controller_snapshot_but_cannot_authorize_exit(tmp_path):
    owner, _, _, recovery, _, _ = prepared_owner(
        tmp_path, editor_error=RuntimeError("editor unavailable"))
    try:
        owner.controller.edit("controller state")
        outcome = owner.capture_catastrophic_snapshot(timeout=2)
        assert outcome.dirty and outcome.snapshot_verified
        assert not outcome.latest_verified and not outcome.safe_to_exit
        assert "editor unavailable" in outcome.error
        snapshot = recovery.load(outcome.snapshot_path)
        assert snapshot["content"]["draft"]["text"] == "controller state"
        assert snapshot["latest_source"] == "controller"
        assert not snapshot["latest_verified"]
        assert "editor unavailable" in snapshot["editor_error"]
    finally:
        owner.writer.close()


def test_emergency_capture_waits_for_inflight_ordinary_save_then_keeps_newer_revision(tmp_path):
    owner, content, _, recovery, entered, release = prepared_owner(
        tmp_path, editor_text="newer editor text", slow=True)
    try:
        owner.controller.edit("older in flight")
        owner.controller._submit()
        assert entered.wait(2)
        owner.surface.text = "newer editor text"
        # The single writer is busy on revision 1. Capture queues the immutable
        # revision-2 recovery snapshot behind it.
        import threading
        result = []
        errors = []
        finished = threading.Event()

        def capture():
            try:
                result.append(owner.capture_catastrophic_snapshot(timeout=4))
            except BaseException as error:
                errors.append(error)
            finally:
                finished.set()

        # Owner-thread enforcement must reject moving capture to another thread.
        thread = threading.Thread(target=capture)
        thread.start()
        thread.join(2)
        assert result == [] and len(errors) == 1
        assert isinstance(errors[0], RuntimeError) and "owner thread" in str(errors[0])
        assert finished.is_set()
        # Retry on the real owner thread after releasing the prior write.
        release.set()
        outcome = owner.capture_catastrophic_snapshot(timeout=3)
        assert outcome.snapshot_verified and outcome.latest_verified
        snapshot = recovery.load(outcome.snapshot_path)
        assert snapshot["content"]["draft"]["text"] == "newer editor text"
        assert snapshot["content_revision"] == 2
        assert content.load()["draft"]["text"] == "older in flight"
    finally:
        release.set()
        owner.writer.close()


def _entrypoint_function():
    source = ROOT / "main.py"
    tree = ast.parse(source.read_text(encoding="utf-8-sig"))
    function = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "_run_application_entrypoint"
    )
    namespace = {}
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), "exec"), namespace)
    return namespace["_run_application_entrypoint"], source


class EntryApp:
    def __init__(self, error, outcome):
        self.error = error
        self.outcome = outcome
        self.capture_calls = 0
        self.retry_calls = 0

    def run(self):
        raise self.error

    def prepare_catastrophic_notes_failure(self, error):
        assert error is self.error
        self.capture_calls += 1
        setattr(error, "_snaparc_notes_catastrophic_outcome", self.outcome)
        return self.outcome

    def retry_catastrophic_notes_snapshot(self):
        self.retry_calls += 1
        return self.outcome


def test_actual_entrypoint_contains_unverified_dirty_failure_before_reraise():
    entrypoint, source = _entrypoint_function()
    original = RuntimeError("original")
    outcome = CatastrophicNotesOutcome(
        dirty=True,
        snapshot_verified=False,
        latest_verified=False,
        snapshot_path=None,
        content_revision=2,
        metadata_revision=1,
        error="disk unavailable",
    )
    app = EntryApp(original, outcome)
    holds = []

    def containment(actual_app, error):
        assert actual_app is app and error is original
        assert find_catastrophic_outcome(error) is outcome
        holds.append("contained")
        raise LookupError("probe stop")

    namespace = entrypoint.__globals__
    namespace["ScreenshotApp"] = lambda: app
    namespace["contain_catastrophic_failure"] = containment
    namespace["_import_requested_notes_snapshot"] = lambda: None
    with pytest.raises(LookupError, match="probe stop"):
        entrypoint()
    assert app.capture_calls == 1 and holds == ["contained"]
    assert Path(entrypoint.__code__.co_filename).resolve() == source


def test_actual_entrypoint_reraises_original_after_verified_snapshot():
    entrypoint, _ = _entrypoint_function()
    original = RuntimeError("original")
    outcome = CatastrophicNotesOutcome(
        dirty=True,
        snapshot_verified=True,
        latest_verified=True,
        snapshot_path="recovery-verified.json",
        content_revision=1,
        metadata_revision=0,
    )
    app = EntryApp(original, outcome)
    seen = []

    entrypoint.__globals__["ScreenshotApp"] = lambda: app
    entrypoint.__globals__["_import_requested_notes_snapshot"] = lambda: None
    entrypoint.__globals__["contain_catastrophic_failure"] = (
        lambda actual_app, error: seen.append(find_catastrophic_outcome(error))
    )
    with pytest.raises(RuntimeError) as caught:
        entrypoint()
    assert caught.value is original
    assert seen == [outcome] and app.capture_calls == 1


def test_recovery_discovery_warning_failure_falls_back_to_visible_path(capsys, tmp_path):
    owner = NotesOwner(SimpleNamespace(), SimpleNamespace())
    snapshot = tmp_path / "recovery-00000000000000000000000000000000.json"
    owner.recovery_candidates = [
        SimpleNamespace(path=snapshot, valid=True, error=None)
    ]

    class BrokenWarning:
        def publish(self, message):
            raise OSError("notification unavailable")

    owner.warning = BrokenWarning()
    owner.report_recovery_candidates()
    output = capsys.readouterr().out
    assert "notification unavailable" in output
    assert str(snapshot) in output


def test_actual_startup_import_is_explicit_and_preserves_previous_files(tmp_path, capsys):
    directory = tmp_path / "data" / "sticky_notes"
    content = NotesStore(directory)
    metadata = NotesMetadataStore(directory)
    previous, previous_meta = content.load(), metadata.load()
    previous["draft"]["text"] = "previous"
    content.save(previous)
    metadata.save(previous_meta)
    previous_notes = content.path.read_bytes()
    previous_metadata = metadata.path.read_bytes()

    recovered = copy.deepcopy(previous)
    recovered["draft"]["text"] = "explicitly recovered Tiếng Việt 🐉"
    recovered_meta = copy.deepcopy(previous_meta)
    recovered_meta["x"] = -444
    store = RecoverySnapshotStore(directory)
    snapshot = build_recovery_snapshot(
        recovered,
        recovered_meta,
        content_revision=3,
        content_saved_revision=1,
        metadata_revision=2,
        metadata_saved_revision=1,
        latest_source="editor",
        latest_verified=True,
        editor_error=None,
    )
    snapshot_path = store.save(snapshot)

    source = ROOT / "main.py"
    tree = ast.parse(source.read_text(encoding="utf-8-sig"))
    function = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_import_requested_notes_snapshot"
    )
    import os
    fake_sys = SimpleNamespace(
        argv=["snaparc", f"--recover-notes-snapshot={snapshot_path}"])
    namespace = {
        "sys": fake_sys,
        "os": os,
        "BASE_DIR": str(tmp_path),
        "pop_recovery_snapshot_argument": pop_recovery_snapshot_argument,
        "RecoverySnapshotStore": RecoverySnapshotStore,
    }
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), "exec"),
         namespace)
    result = namespace["_import_requested_notes_snapshot"]()

    assert fake_sys.argv == ["snaparc"]
    assert result.snapshot == snapshot_path.resolve()
    assert result.notes_backup.read_bytes() == previous_notes
    assert result.metadata_backup.read_bytes() == previous_metadata
    assert NotesStore(directory).load() == recovered
    assert NotesMetadataStore(directory).load() == recovered_meta
    output = capsys.readouterr().out
    assert str(snapshot_path) in output
    assert str(result.notes_backup) in output
    assert str(result.metadata_backup) in output


def test_broken_stderr_cannot_escape_dirty_containment_before_hold():
    class Broken:
        def isatty(self):
            return False
        def write(self, value):
            raise OSError("stderr unavailable")
        def flush(self):
            raise OSError("stderr unavailable")

    class App:
        retry_calls = 0
        def retry_catastrophic_notes_snapshot(self):
            self.retry_calls += 1
            raise AssertionError("no automatic retry")

    class ProbeStop(BaseException):
        pass

    error = RuntimeError("catastrophic")
    attach_catastrophic_outcome(
        error,
        CatastrophicNotesOutcome(
            dirty=True,
            snapshot_verified=False,
            latest_verified=False,
            snapshot_path=None,
            content_revision=2,
            metadata_revision=1,
            error="injected persistence failure",
        ),
    )
    held = []
    app = App()

    def hold():
        held.append("held")
        raise ProbeStop()

    with pytest.raises(ProbeStop):
        contain_catastrophic_failure(
            app,
            error,
            stdin=False,
            stderr=Broken(),
            hold=hold,
        )
    assert held == ["held"]
    assert app.retry_calls == 0
    assert find_catastrophic_outcome(error).error == "injected persistence failure"


def test_closed_stderr_cannot_escape_dirty_containment_before_hold():
    import io

    stream = io.StringIO()
    stream.close()
    error = RuntimeError("catastrophic")
    attach_catastrophic_outcome(
        error,
        CatastrophicNotesOutcome(
            dirty=True,
            snapshot_verified=False,
            latest_verified=False,
            snapshot_path=None,
            content_revision=1,
            metadata_revision=0,
            error="closed output",
        ),
    )
    held = []

    class ProbeStop(BaseException):
        pass

    def hold():
        held.append("held")
        raise ProbeStop()

    with pytest.raises(ProbeStop):
        contain_catastrophic_failure(
            SimpleNamespace(retry_catastrophic_notes_snapshot=lambda: None),
            error,
            stdin=False,
            stderr=stream,
            hold=hold,
        )
    assert held == ["held"]


def test_no_console_child_with_unverified_dirty_state_stays_alive_until_killed():
    code = r"""
import ast
from pathlib import Path
from src.core.notes_emergency import (
    CatastrophicNotesOutcome, attach_catastrophic_outcome,
    contain_catastrophic_failure,
)
source = Path("main.py").resolve()
tree = ast.parse(source.read_text(encoding="utf-8-sig"))
function = next(node for node in tree.body
                if isinstance(node, ast.FunctionDef)
                and node.name == "_run_application_entrypoint")
error = RuntimeError("catastrophic")
outcome = CatastrophicNotesOutcome(
    dirty=True, snapshot_verified=False, latest_verified=False,
    snapshot_path=None, content_revision=1, metadata_revision=0,
    error="injected persistence failure")
class App:
    def run(self):
        raise error
    def prepare_catastrophic_notes_failure(self, current):
        assert current is error
        attach_catastrophic_outcome(current, outcome)
        return outcome
    def retry_catastrophic_notes_snapshot(self):
        raise AssertionError("no automatic retry")
namespace = {
    "ScreenshotApp": App,
    "_import_requested_notes_snapshot": lambda: None,
    "contain_catastrophic_failure": contain_catastrophic_failure,
}
exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), "exec"), namespace)
namespace["_run_application_entrypoint"]()
raise SystemExit(91)
"""
    process = subprocess.Popen(
        [sys.executable, "-c", code],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    timed_out = None
    try:
        with pytest.raises(subprocess.TimeoutExpired) as caught:
            process.communicate(timeout=2.0)
        timed_out = caught.value
        assert process.poll() is None, "Unsafe dirty failure returned from containment"
    finally:
        process.kill()
        _, trailing_stderr = process.communicate(timeout=3)
    captured_stderr = (timed_out.stderr or "") + (trailing_stderr or "")
    assert "will not exit automatically" in captured_stderr
    assert "No independently verified manual recovery channel" in captured_stderr
