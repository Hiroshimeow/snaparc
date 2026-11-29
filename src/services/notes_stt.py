"""Notes-owned STT coordination with stable note identity and fail-closed live access."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import threading
import uuid


@dataclass
class _RequestState:
    request_id: str
    note_id: str
    source_path: str
    state: str = "pending"


class NotesSttCoordinator:
    def __init__(
        self,
        controller,
        dispatch_ui,
        recorder,
        *,
        transcribe_fn=None,
        permission_fn=None,
        status_fn=None,
        note_updated_fn=None,
    ):
        self.controller = controller
        self.dispatch_ui = dispatch_ui
        self.recorder = recorder
        self.transcribe_fn = transcribe_fn
        self.permission_fn = permission_fn or (lambda: False)
        self.status_fn = status_fn or (lambda _message: None)
        self.note_updated_fn = note_updated_fn or (lambda _ident: None)
        self._requests = {}
        self._lock = threading.Lock()
        self.admission_lock = threading.RLock()
        self._record_target = None
        self._closed = False

    def request_state(self, request_id):
        with self._lock:
            item = self._requests.get(request_id)
            return item.state if item is not None else None

    def _set_status(self, message):
        try:
            self.status_fn(str(message))
        except Exception:
            pass

    def submit(self, note_id, source_path):
        request_id = uuid.uuid4().hex
        item = _RequestState(request_id, str(note_id), str(source_path))
        with self._lock:
            if self._closed:
                item.state = "closed"
            self._requests[request_id] = item
        if item.state == "closed":
            return request_id
        if not self.permission_fn():
            with self._lock:
                item.state = "failed"
            self._set_status("Notes STT permission denied")
            return request_id
        if not callable(self.transcribe_fn):
            with self._lock:
                item.state = "failed"
            self._set_status("Notes STT provider unavailable")
            return request_id

        self._set_status("Transcribing")
        try:
            self.transcribe_fn(
                str(source_path),
                lambda text: self._provider_success(request_id, text),
                lambda error: self._provider_error(request_id, error),
            )
        except Exception as exc:
            self._provider_error(request_id, exc)
        return request_id

    def _claim_terminal(self, request_id, terminal):
        with self._lock:
            item = self._requests.get(request_id)
            if item is None or item.state != "pending":
                return None
            if self._closed or self.controller.closed:
                item.state = "closed"
                return None
            item.state = terminal
            return item

    def _provider_success(self, request_id, text):
        with self.admission_lock:
            item = self._claim_terminal(request_id, "queued_success")
            if item is None:
                return
            if not self.dispatch_ui(lambda: self._apply_success(item, text)):
                with self._lock:
                    item.state = "closed"

    def _provider_error(self, request_id, error):
        with self.admission_lock:
            item = self._claim_terminal(request_id, "queued_error")
            if item is None:
                return
            message = str(error) or type(error).__name__
            if not self.dispatch_ui(lambda: self._apply_error(item, message)):
                with self._lock:
                    item.state = "closed"

    def _apply_success(self, item, text):
        if self._closed or self.controller.closed:
            with self._lock:
                item.state = "closed"
            return
        try:
            self.controller.append_to_note(item.note_id, text)
        except Exception as exc:
            with self._lock:
                item.state = "failed"
            self._set_status(f"Notes STT error: {exc}")
            return
        with self._lock:
            item.state = "succeeded"
        self._set_status("Notes")
        try:
            self.note_updated_fn(item.note_id)
        except Exception:
            pass

    def _apply_error(self, item, message):
        if self._closed or self.controller.closed:
            with self._lock:
                item.state = "closed"
            return
        with self._lock:
            item.state = "failed"
        self._set_status(f"Notes STT error: {message}")

    def toggle_recording(self, note_id):
        if self._closed:
            return False
        if getattr(self.recorder, "is_recording", False):
            target = self._record_target
            self._record_target = None
            try:
                path = self.recorder.stop_recording()
            except Exception as exc:
                self._set_status(f"Recording error: {exc}")
                return False
            if not path or not target:
                self._set_status("Recording failed")
                return False
            self.submit(target, path)
            return True

        self._record_target = str(note_id)
        try:
            started = bool(self.recorder.start_recording())
        except Exception as exc:
            self._record_target = None
            self._set_status(f"Recording error: {exc}")
            return False
        if not started:
            self._record_target = None
            self._set_status("Recording failed")
            return False
        self._set_status("Recording")
        return True

    def close(self):
        with self.admission_lock:
            with self._lock:
                if self._closed:
                    return
                self._closed = True
                for item in self._requests.values():
                    if item.state in {"pending", "queued_success", "queued_error"}:
                        item.state = "closed"
        self._record_target = None
        if getattr(self.recorder, "is_recording", False):
            try:
                self.recorder.stop_recording()
            except Exception:
                pass
