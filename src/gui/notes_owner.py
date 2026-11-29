"""One root-owned Notes resource group; failed initialization is quarantined."""
import time
import tkinter as tk
from pathlib import Path
from src.core.notes_store import NotesStore, NotesWriter
from src.core.notes_metadata import NotesMetadataStore
from src.core.notes_controller import NotesController
from src.core.notes_emergency import (
    CatastrophicNotesOutcome,
    RecoverySnapshotStore,
    build_recovery_snapshot,
)
from src.gui.sticky_notes import StickyNotes
from src.gui.native_warning import NativeWarning


class NotesOwner:
    def __init__(self, root, bridge):
        self.root = root
        self.bridge = bridge
        self.writer = self.controller = self.surface = None
        self.stt = None
        self.stt_dispatcher = None
        self.notes_recorder = None
        self.failure = None
        self.warning = NativeWarning()
        self.ready = False
        self.recovery = None
        self.retry_button = None
        self.directory = None
        self.recovery_store = None
        self.recovery_candidates = []
        self._emergency_revision = 0

    @classmethod
    def attach(
        cls,
        root,
        bridge,
        directory,
        *,
        stt_permission_fn=None,
        transcribe_fn=None,
        recorder_factory=None,
    ):
        existing = getattr(root, "_notes_owner", None)
        if existing is not None:
            return existing
        owner = cls(root, bridge)
        root._notes_owner = owner
        owner.directory = Path(directory).resolve()
        owner.recovery_store = RecoverySnapshotStore(owner.directory)
        try:
            content, metadata = NotesStore(owner.directory), NotesMetadataStore(owner.directory)
            doc, meta = content.load(), metadata.load()
            owner.writer = NotesWriter(
                content.save,
                metadata_save=metadata.save,
                recovery_save=owner.recovery_store.save,
            )
            owner.controller = NotesController(doc, owner.writer, root.after,
                                               root.after_cancel, time.monotonic,
                                               metadata=meta)
            owner.surface = StickyNotes.__new__(StickyNotes)
            StickyNotes.__init__(owner.surface, root, owner.controller, bridge)
            if hasattr(owner.surface, "record_button"):
                from src.services.notes_stt import NotesSttCoordinator
                if recorder_factory is None:
                    from src.utils.AudioRecorder import AudioRecorder
                    recorder_factory = AudioRecorder
                dispatch_ui = lambda _callback: False
                if callable(transcribe_fn):
                    from src.gui.notes_ui_dispatcher import NotesUiDispatcher
                    owner.stt_dispatcher = NotesUiDispatcher(root)
                    dispatch_ui = owner.stt_dispatcher.submit
                owner.notes_recorder = recorder_factory(
                    output_folder=str((owner.directory / "recordings").resolve())
                )
                owner.stt = NotesSttCoordinator(
                    owner.controller,
                    dispatch_ui,
                    owner.notes_recorder,
                    transcribe_fn=transcribe_fn,
                    permission_fn=stt_permission_fn or (lambda: False),
                    status_fn=owner._stt_status,
                    note_updated_fn=owner._stt_note_updated,
                )
                owner.surface.stt = owner.stt
                owner.surface.record_button.configure(state="normal")
            owner.ready = True
            owner.recovery_candidates = owner.recovery_store.discover()
            owner.report_recovery_candidates()
        except Exception as exc:
            owner.failure = str(exc)
            try:
                owner._cleanup_partial()
            except Exception as cleanup:
                owner.failure += "; cleanup incomplete: " + str(cleanup)
            try:
                owner.report_failure()
            except Exception as report:
                print("Notes warning delivery failed:", report)
        return owner

    def _stt_status(self, message):
        surface = self.surface
        if surface is None or not getattr(surface, "alive", lambda: False)():
            return
        surface.status.set(str(message))

    def _stt_note_updated(self, ident):
        surface = self.surface
        if surface is None or not getattr(surface, "alive", lambda: False)():
            return
        try:
            if surface._active()["id"] == ident:
                surface._load_editor()
        except Exception as exc:
            surface.status.set(str(exc))

    def report_recovery_candidates(self):
        valid = [item for item in self.recovery_candidates if item.valid]
        invalid = [item for item in self.recovery_candidates if not item.valid]
        if not valid and not invalid:
            return
        lines = ["Sticky Notes recovery snapshots were found; no snapshot was imported automatically."]
        lines.extend("Verified: " + str(item.path) for item in valid)
        lines.extend("Invalid retained snapshot: " + str(item.path) for item in invalid)
        message = "\n".join(lines)
        try:
            self.warning.publish(message)
        except Exception as exc:
            print("Notes recovery snapshot notification failed:", exc)
            print(message)

    def capture_catastrophic_snapshot(self, timeout=5):
        controller, writer = self.controller, self.writer
        if controller is None or writer is None or self.recovery_store is None:
            return CatastrophicNotesOutcome(
                dirty=False,
                snapshot_verified=False,
                latest_verified=True,
                snapshot_path=None,
                content_revision=0,
                metadata_revision=0,
                error=self.failure,
            )
        controller._assert_owner()
        latest_source = "controller"
        latest_verified = True
        editor_error = None
        surface = self.surface
        if (surface is not None and not controller.closed
                and getattr(surface, "alive", lambda: False)()):
            latest_source = "editor"
            try:
                surface._sync()
            except BaseException as exc:
                latest_source = "controller"
                latest_verified = False
                editor_error = str(exc) or type(exc).__name__
        content = controller.document
        metadata = controller.metadata
        content_revision = controller.revision
        metadata_revision = controller.metadata_revision
        content_saved = writer.saved_revision
        metadata_saved = (
            writer.metadata.saved_revision if writer.metadata is not None else 0)
        dirty = (
            not latest_verified
            or content_saved < content_revision
            or metadata_saved < metadata_revision
        )
        if not dirty:
            return CatastrophicNotesOutcome(
                dirty=False,
                snapshot_verified=False,
                latest_verified=latest_verified,
                snapshot_path=None,
                content_revision=content_revision,
                metadata_revision=metadata_revision,
                error=editor_error,
            )
        if metadata is None or writer.recovery is None:
            return CatastrophicNotesOutcome(
                dirty=True,
                snapshot_verified=False,
                latest_verified=latest_verified,
                snapshot_path=None,
                content_revision=content_revision,
                metadata_revision=metadata_revision,
                error=editor_error or "Emergency Notes persistence is unavailable",
            )
        snapshot = build_recovery_snapshot(
            content,
            metadata,
            content_revision=content_revision,
            content_saved_revision=content_saved,
            metadata_revision=metadata_revision,
            metadata_saved_revision=metadata_saved,
            latest_source=latest_source,
            latest_verified=latest_verified,
            editor_error=editor_error,
        )
        path = self.recovery_store.path_for(snapshot["snapshot_id"])
        self._emergency_revision += 1
        revision = self._emergency_revision
        try:
            writer.recovery.submit(revision, snapshot)
            if not writer.recovery.wait(revision, timeout):
                detail = writer.recovery.error
                if detail is not None:
                    raise RuntimeError(str(detail[1])) from detail[1]
                raise TimeoutError("Emergency Notes snapshot did not complete")
            if self.recovery_store.load(path) != snapshot:
                raise RuntimeError("Emergency Notes snapshot readback mismatch")
        except BaseException as exc:
            detail = str(exc) or type(exc).__name__
            if editor_error:
                detail = editor_error + "; " + detail
            return CatastrophicNotesOutcome(
                dirty=True,
                snapshot_verified=False,
                latest_verified=latest_verified,
                snapshot_path=str(path) if path.exists() else None,
                content_revision=content_revision,
                metadata_revision=metadata_revision,
                error=detail,
            )
        return CatastrophicNotesOutcome(
            dirty=True,
            snapshot_verified=True,
            latest_verified=latest_verified,
            snapshot_path=str(path),
            content_revision=content_revision,
            metadata_revision=metadata_revision,
            error=editor_error,
        )

    def _cleanup_partial(self):
        if self.stt is not None:
            self.stt.close()
        if self.stt_dispatcher is not None:
            self.stt_dispatcher.close()
        if self.surface is not None:
            self.surface._closing = True
            self.bridge.unregister(self.surface)
            window = getattr(self.surface, "window", None)
            if window is not None and window.winfo_exists():
                window.destroy()
                if window.winfo_exists():
                    raise RuntimeError("Partial Notes window still exists")
            self.surface = None
        if self.writer is not None:
            if not self.writer.close():
                raise RuntimeError("Partial Notes writer still active")
            self.writer = self.controller = None

    def report_failure(self):
        self.warning.publish("Sticky Notes: " +
            (self.failure or "Save or shutdown incomplete.") +
            "\nOriginal files retained. Retry Exit/Restart; if recovery is required, inspect Notes storage before restarting.")

    def _close_recovery(self):
        window = self.recovery
        if window is None:
            return
        if window.winfo_exists():
            window.destroy()
            if window.winfo_exists():
                raise RuntimeError("Notes recovery window still exists")
        self.recovery = None
        self.retry_button = None

    def show_recovery(self, retry):
        if self.recovery is not None and (
                not self.recovery.winfo_exists() or self.retry_button is None
                or not self.retry_button.winfo_exists()):
            # Keep partial controls owned until their destruction is verified.
            self._close_recovery()
        if self.recovery is None:
            self.recovery = tk.Toplevel(self.root)
            self.recovery.title("Sticky Notes recovery")
            tk.Label(self.recovery, text="Notes could not close safely. Your data is retained. Retry saving and closing.",
                     wraplength=420, padx=16, pady=16).pack()
            button = tk.Button(self.recovery, text="Retry exit", command=retry)
            button.pack(pady=12)
            self.recovery.protocol("WM_DELETE_WINDOW", lambda: None)
            # Publish the action only after all construction steps succeed.
            self.retry_button = button
        else:
            self.retry_button.configure(command=retry)
        self.recovery.deiconify()
        self.recovery.lift()

    def close(self):
        if self.ready:
            if self.stt is None:
                if not self.surface.close():
                    return False
            else:
                with self.stt.admission_lock:
                    if not self.surface.close():
                        return False
                    self.stt.close()
                    if self.stt_dispatcher is not None:
                        self.stt_dispatcher.close()
        else:
            self._cleanup_partial()
        self.warning.close()
        self._close_recovery()
        return True
