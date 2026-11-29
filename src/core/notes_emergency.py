"""Catastrophic Sticky Notes retention and explicit recovery primitives.

Emergency snapshots are separate from ordinary notes.json/metadata.json. They are
written by the existing NotesWriter worker and are never imported automatically.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
import json
import os
from pathlib import Path
import tempfile
import threading
import uuid

from src.core.notes_metadata import NotesMetadataStore, validate_metadata
from src.core.notes_store import (
    NotesStore,
    RecoveryRequired,
    _unique_members,
    validate,
)


SNAPSHOT_PREFIX = "recovery-"
SNAPSHOT_SUFFIX = ".json"
OUTCOME_ATTR = "_snaparc_notes_catastrophic_outcome"


@dataclass(frozen=True)
class RecoveryCandidate:
    path: Path
    valid: bool
    error: str | None = None


@dataclass(frozen=True)
class RecoveryImportResult:
    snapshot: Path
    notes_backup: Path | None
    metadata_backup: Path | None


@dataclass(frozen=True)
class CatastrophicNotesOutcome:
    dirty: bool
    snapshot_verified: bool
    latest_verified: bool
    snapshot_path: str | None
    content_revision: int
    metadata_revision: int
    error: str | None = None

    @property
    def safe_to_exit(self):
        return not self.dirty or (self.snapshot_verified and self.latest_verified)


def _valid_revision(value):
    return type(value) is int and value >= 0


def validate_recovery_snapshot(snapshot):
    expected = {
        "version",
        "snapshot_id",
        "content_revision",
        "content_saved_revision",
        "metadata_revision",
        "metadata_saved_revision",
        "latest_source",
        "latest_verified",
        "editor_error",
        "content",
        "metadata",
    }
    if not isinstance(snapshot, dict) or set(snapshot) != expected:
        raise ValueError("Invalid emergency snapshot fields")
    if snapshot["version"] != 1 or type(snapshot["version"]) is not int:
        raise ValueError("Invalid emergency snapshot version")
    ident = snapshot["snapshot_id"]
    if not isinstance(ident, str) or uuid.UUID(hex=ident).hex != ident:
        raise ValueError("Invalid emergency snapshot identity")
    for name in (
        "content_revision",
        "content_saved_revision",
        "metadata_revision",
        "metadata_saved_revision",
    ):
        if not _valid_revision(snapshot[name]):
            raise ValueError("Invalid emergency snapshot revision")
    if snapshot["content_saved_revision"] > snapshot["content_revision"]:
        raise ValueError("Saved content revision cannot exceed captured revision")
    if snapshot["metadata_saved_revision"] > snapshot["metadata_revision"]:
        raise ValueError("Saved metadata revision cannot exceed captured revision")
    if snapshot["latest_source"] not in ("editor", "controller"):
        raise ValueError("Invalid emergency snapshot source")
    if type(snapshot["latest_verified"]) is not bool:
        raise ValueError("Invalid emergency snapshot verification flag")
    if snapshot["latest_source"] == "editor" and not snapshot["latest_verified"]:
        raise ValueError("Editor source must be verified")
    if snapshot["editor_error"] is not None and not isinstance(snapshot["editor_error"], str):
        raise ValueError("Invalid emergency snapshot editor error")
    validate(snapshot["content"])
    validate_metadata(snapshot["metadata"])


def build_recovery_snapshot(
    content,
    metadata,
    *,
    content_revision,
    content_saved_revision,
    metadata_revision,
    metadata_saved_revision,
    latest_source,
    latest_verified,
    editor_error,
    snapshot_id=None,
):
    snapshot = {
        "version": 1,
        "snapshot_id": snapshot_id or uuid.uuid4().hex,
        "content_revision": content_revision,
        "content_saved_revision": content_saved_revision,
        "metadata_revision": metadata_revision,
        "metadata_saved_revision": metadata_saved_revision,
        "latest_source": latest_source,
        "latest_verified": latest_verified,
        "editor_error": editor_error,
        "content": copy.deepcopy(content),
        "metadata": copy.deepcopy(metadata),
    }
    validate_recovery_snapshot(snapshot)
    return snapshot


def _atomic_json(path, value, *, prefix):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=prefix, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def _atomic_bytes(path, value, *, prefix):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=prefix, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


class RecoverySnapshotStore:
    """Unique, validated emergency snapshots inside one owned Notes directory."""

    def __init__(self, directory):
        self.directory = Path(directory).resolve()

    def path_for(self, snapshot_id):
        if not isinstance(snapshot_id, str) or uuid.UUID(hex=snapshot_id).hex != snapshot_id:
            raise ValueError("Invalid emergency snapshot identity")
        return self.directory / f"{SNAPSHOT_PREFIX}{snapshot_id}{SNAPSHOT_SUFFIX}"

    def _owned_path(self, path):
        candidate = Path(path)
        if not candidate.is_absolute():
            candidate = self.directory / candidate
        candidate = candidate.resolve()
        if (
            candidate.parent != self.directory
            or not candidate.name.startswith(SNAPSHOT_PREFIX)
            or not candidate.name.endswith(SNAPSHOT_SUFFIX)
        ):
            raise ValueError("Recovery snapshot must be inside the owned Notes directory")
        ident = candidate.name[len(SNAPSHOT_PREFIX):-len(SNAPSHOT_SUFFIX)]
        if uuid.UUID(hex=ident).hex != ident:
            raise ValueError("Invalid emergency snapshot file name")
        return candidate

    def save(self, snapshot):
        validate_recovery_snapshot(snapshot)
        target = self.path_for(snapshot["snapshot_id"])
        if target.exists():
            raise FileExistsError("Emergency snapshot already exists")
        _atomic_json(target, snapshot, prefix=".recovery-")
        readback = self.load(target)
        if readback != snapshot:
            raise RecoveryRequired("Emergency snapshot readback verification failed")
        return target

    def load(self, path):
        target = self._owned_path(path)
        raw = target.read_text(encoding="utf-8")
        snapshot = json.loads(raw, object_pairs_hook=_unique_members)
        validate_recovery_snapshot(snapshot)
        return snapshot

    def discover(self):
        if not self.directory.exists():
            return []
        candidates = []
        for path in sorted(self.directory.glob(f"{SNAPSHOT_PREFIX}*{SNAPSHOT_SUFFIX}")):
            try:
                self.load(path)
            except Exception as exc:
                candidates.append(RecoveryCandidate(path.resolve(), False, str(exc)))
            else:
                candidates.append(RecoveryCandidate(path.resolve(), True, None))
        return candidates

    @staticmethod
    def _backup(path, destination):
        if not path.exists():
            return None, None
        original = path.read_bytes()
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("xb") as stream:
            stream.write(original)
            stream.flush()
            os.fsync(stream.fileno())
        if destination.read_bytes() != original:
            raise RecoveryRequired("Recovery backup verification failed")
        return destination, original

    @staticmethod
    def _restore(path, original):
        if original is None:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            return
        _atomic_bytes(path, original, prefix=".restore-notes-")

    def import_snapshot(self, path):
        """Explicitly import one snapshot while retaining exact primary backups."""
        target = self._owned_path(path)
        snapshot = self.load(target)
        self.directory.mkdir(parents=True, exist_ok=True)
        import_id = uuid.uuid4().hex
        notes_path = self.directory / "notes.json"
        metadata_path = self.directory / "metadata.json"
        notes_backup_path = self.directory / f"before-recovery-{import_id}-notes.json"
        metadata_backup_path = self.directory / f"before-recovery-{import_id}-metadata.json"
        notes_backup, notes_original = self._backup(notes_path, notes_backup_path)
        try:
            metadata_backup, metadata_original = self._backup(
                metadata_path, metadata_backup_path)
        except Exception:
            if notes_backup is not None:
                notes_backup.unlink(missing_ok=True)
            raise
        try:
            _atomic_json(notes_path, snapshot["content"], prefix=".import-notes-")
            _atomic_json(metadata_path, snapshot["metadata"], prefix=".import-metadata-")
            if NotesStore(self.directory).load() != snapshot["content"]:
                raise RecoveryRequired("Imported Notes content verification failed")
            if NotesMetadataStore(self.directory).load() != snapshot["metadata"]:
                raise RecoveryRequired("Imported Notes metadata verification failed")
        except BaseException as error:
            rollback_error = None
            try:
                self._restore(notes_path, notes_original)
                self._restore(metadata_path, metadata_original)
            except BaseException as exc:
                rollback_error = exc
            if rollback_error is not None:
                raise RecoveryRequired(
                    f"Recovery import failed and rollback is incomplete; backups retained: "
                    f"{notes_backup}, {metadata_backup}") from rollback_error
            raise error
        return RecoveryImportResult(target, notes_backup, metadata_backup)


def attach_catastrophic_outcome(error, outcome):
    setattr(error, OUTCOME_ATTR, outcome)
    return outcome


def find_catastrophic_outcome(error):
    seen = set()
    current = error
    while isinstance(current, BaseException) and id(current) not in seen:
        seen.add(id(current))
        outcome = getattr(current, OUTCOME_ATTR, None)
        if isinstance(outcome, CatastrophicNotesOutcome):
            return outcome
        current = current.__cause__ if current.__cause__ is not None else current.__context__
    return None


def pop_recovery_snapshot_argument(argv):
    prefix = "--recover-notes-snapshot="
    matches = [(index, value[len(prefix):]) for index, value in enumerate(argv)
               if isinstance(value, str) and value.startswith(prefix)]
    if len(matches) > 1:
        raise ValueError("Only one Notes recovery snapshot may be imported")
    if not matches:
        return None
    index, value = matches[0]
    if not value:
        raise ValueError("Notes recovery snapshot path is empty")
    del argv[index]
    return value


def _best_effort_print(message, stream):
    if stream is None or stream is False:
        return False
    try:
        print(message, file=stream, flush=True)
        return True
    except Exception:
        return False


def _console_usable(stream, *, writable=False):
    try:
        if stream is None or not stream.isatty():
            return False
        if writable:
            stream.write("")
            stream.flush()
        return True
    except Exception:
        return False


def contain_catastrophic_failure(app, error, *, stdin=None, stderr=None, hold=None):
    """Prevent process loss while dirty Notes lack a verified latest snapshot.

    This function never retries automatically. An interactive console can request
    discrete retries. Without a verified manual channel it blocks without polling
    so the owning process remains alive for external/manual intervention.
    """
    import sys

    outcome = find_catastrophic_outcome(error)
    if outcome is None or outcome.safe_to_exit:
        if outcome is not None and stderr is not False:
            target = stderr if stderr is not None else sys.stderr
            if outcome.snapshot_verified and outcome.snapshot_path:
                _best_effort_print(
                    "Sticky Notes emergency snapshot verified: " + outcome.snapshot_path,
                    target,
                )
        return outcome

    target = sys.stderr if stderr is None else stderr
    source = sys.stdin if stdin is None else stdin
    _best_effort_print(
        "Sticky Notes could not verify the latest dirty state. "
        "The process will not exit automatically.",
        target,
    )
    if outcome.snapshot_path:
        _best_effort_print("Unverified emergency snapshot: " + outcome.snapshot_path, target)
    if outcome.error:
        _best_effort_print("Recovery detail: " + outcome.error, target)

    if _console_usable(source) and _console_usable(target, writable=True):
        while True:
            if not _best_effort_print(
                    "Type R then Enter to retry the emergency snapshot.", target):
                break
            try:
                line = source.readline()
            except (EOFError, OSError, ValueError):
                break
            if line == "":
                break
            if line.strip().lower() not in ("r", "retry"):
                continue
            try:
                retried = app.retry_catastrophic_notes_snapshot()
            except BaseException as retry_error:
                if not _best_effort_print(
                        "Emergency snapshot retry failed: " + str(retry_error), target):
                    break
                continue
            if isinstance(retried, CatastrophicNotesOutcome) and retried.safe_to_exit:
                if retried.snapshot_path:
                    _best_effort_print(
                        "Sticky Notes emergency snapshot verified: " + retried.snapshot_path,
                        target,
                    )
                return retried
            outcome = retried if isinstance(retried, CatastrophicNotesOutcome) else outcome
            if outcome.error and not _best_effort_print(
                    "Emergency snapshot remains unverified: " + outcome.error, target):
                break

    _best_effort_print(
        "No independently verified manual recovery channel is available; "
        "holding the process with Notes ownership retained.",
        target,
    )
    if hold is None:
        blocker = threading.Event()
        hold = blocker.wait
    hold()
    raise RuntimeError("Catastrophic Notes hold returned without verified recovery")
