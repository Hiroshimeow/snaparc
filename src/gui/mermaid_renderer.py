from __future__ import annotations

from collections import OrderedDict, defaultdict
from dataclasses import dataclass
import atexit
import base64
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import uuid


MERMAID_VERSION = "12.4.0"
MERMAID_BUNDLE_SHA256 = "C0891E4C0413D0710AD193B431D8CBBE9D031636E51C467D11DAA4721BA22094"
MAX_CACHE_ENTRIES = 16
MAX_CACHE_BYTES = 32 * 1024 * 1024
MAX_SOURCE_CHARS = 50_000
MAX_DIMENSION = 4096
MAX_PIXELS = 4_000_000
DEFAULT_TIMEOUT = 15.0


@dataclass(frozen=True)
class RenderKey:
    source: str
    theme: str
    version: str
    bundle_hash: str


@dataclass(frozen=True)
class CachedImage:
    png: bytes
    width: int
    height: int


@dataclass(frozen=True)
class RenderCompletion:
    request_id: str
    owner: str
    token: object
    ok: bool
    png: bytes | None = None
    width: int = 0
    height: int = 0
    error: str = ""
    from_cache: bool = False


class MermaidCache:
    def __init__(self, *, max_entries=MAX_CACHE_ENTRIES, max_bytes=MAX_CACHE_BYTES):
        self.max_entries = int(max_entries)
        self.max_bytes = int(max_bytes)
        self._items: OrderedDict[RenderKey, CachedImage] = OrderedDict()
        self._bytes = 0
        self._lock = threading.RLock()

    @property
    def entry_count(self) -> int:
        with self._lock:
            return len(self._items)

    @property
    def byte_size(self) -> int:
        with self._lock:
            return self._bytes

    def get(self, key: RenderKey) -> CachedImage | None:
        with self._lock:
            item = self._items.get(key)
            if item is None:
                return None
            self._items.move_to_end(key)
            return item

    def put(self, key: RenderKey, png: bytes, width: int, height: int) -> None:
        payload = bytes(png)
        if len(payload) > self.max_bytes:
            return
        with self._lock:
            old = self._items.pop(key, None)
            if old is not None:
                self._bytes -= len(old.png)
            self._items[key] = CachedImage(payload, int(width), int(height))
            self._bytes += len(payload)
            while self._items and (
                len(self._items) > self.max_entries or self._bytes > self.max_bytes
            ):
                _old_key, old_value = self._items.popitem(last=False)
                self._bytes -= len(old_value.png)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._bytes = 0


class SubprocessMermaidBackend:
    def __init__(self, *, timeout=DEFAULT_TIMEOUT):
        self.timeout = float(timeout)
        self._process: subprocess.Popen | None = None
        self._reader: threading.Thread | None = None
        self._responses: queue.Queue[dict] = queue.Queue()
        self._counter = 0
        self._render_lock = threading.Lock()
        self._process_lock = threading.Lock()

    def _command(self) -> list[str]:
        if getattr(sys, "frozen", False):
            return [sys.executable, "--snaparc-mermaid-worker"]
        return [sys.executable, "-m", "src.gui.mermaid_renderer_worker"]

    def _ensure_started(self) -> None:
        with self._process_lock:
            if self._process is not None and self._process.poll() is None:
                return
            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            env.pop("PYTHONHOME", None)
            env.pop("PYTHONPATH", None)
            process = subprocess.Popen(
                self._command(),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                bufsize=1,
                env=env,
                cwd=str(Path(__file__).resolve().parents[2]),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self._process = process
            self._reader = threading.Thread(
                target=self._read_stdout,
                args=(process,),
                name="MermaidRendererReader",
                daemon=True,
            )
            self._reader.start()

    def _read_stdout(self, process) -> None:
        if process.stdout is None:
            return
        for line in process.stdout:
            try:
                self._responses.put(json.loads(line))
            except Exception:
                continue

    def render(self, source: str, theme: str) -> dict:
        with self._render_lock:
            self._ensure_started()
            with self._process_lock:
                process = self._process
            if process is None or process.stdin is None:
                return {"ok": False, "error": "renderer process unavailable"}
            self._counter += 1
            request_id = f"r{self._counter}"
            request = {
                "id": request_id,
                "source": source,
                "theme": "light" if theme == "light" else "dark",
            }
            try:
                process.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
                process.stdin.flush()
            except Exception as exc:
                return {"ok": False, "error": f"renderer write failed: {exc}"}

            deadline = __import__("time").monotonic() + self.timeout
            deferred = []
            try:
                while __import__("time").monotonic() < deadline:
                    remaining = max(0.01, deadline - __import__("time").monotonic())
                    try:
                        response = self._responses.get(timeout=min(0.25, remaining))
                    except queue.Empty:
                        if process.poll() is not None:
                            stderr = ""
                            try:
                                stderr = process.stderr.read() if process.stderr else ""
                            except Exception:
                                pass
                            return {
                                "ok": False,
                                "error": "renderer process exited" + (": " + stderr[-500:] if stderr else ""),
                            }
                        continue
                    if str(response.get("id", "")) == request_id:
                        for other in deferred:
                            self._responses.put(other)
                        return response
                    deferred.append(response)
            finally:
                for other in deferred:
                    self._responses.put(other)
            return {"ok": False, "error": "renderer timeout"}

    def stop(self) -> None:
        with self._process_lock:
            process = self._process
            self._process = None
        if process is None:
            return
        try:
            if process.stdin and process.poll() is None:
                process.stdin.write('{"op":"stop"}\n')
                process.stdin.flush()
        except Exception:
            pass
        try:
            process.wait(timeout=0.5)
        except Exception:
            try:
                process.terminate()
                process.wait(timeout=0.75)
            except Exception:
                try:
                    process.kill()
                    process.wait(timeout=0.5)
                except Exception:
                    pass


@dataclass(frozen=True)
class _Request:
    request_id: str
    owner: str
    source: str
    theme: str
    token: object


class MermaidRendererService:
    def __init__(self, *, backend_factory=SubprocessMermaidBackend):
        self._backend_factory = backend_factory
        self._backend = None
        self._cache = MermaidCache()
        self._requests: queue.Queue[_Request | None] = queue.Queue()
        self._completions: dict[str, list[RenderCompletion]] = defaultdict(list)
        self._detached: set[str] = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run,
            name="MermaidRendererService",
            daemon=True,
        )
        self._thread.start()

    @property
    def cache(self) -> MermaidCache:
        return self._cache

    def _key(self, source: str, theme: str) -> RenderKey:
        return RenderKey(
            source,
            "light" if theme == "light" else "dark",
            MERMAID_VERSION,
            MERMAID_BUNDLE_SHA256,
        )

    def submit(self, owner: str, source: str, theme: str, *, token=None) -> str:
        request_id = uuid.uuid4().hex
        owner = str(owner)
        source = str(source or "")
        theme = "light" if theme == "light" else "dark"
        if len(source) > MAX_SOURCE_CHARS:
            self._store(RenderCompletion(
                request_id, owner, token, False,
                error=f"Mermaid source exceeds {MAX_SOURCE_CHARS} characters",
            ))
            return request_id

        cached = self._cache.get(self._key(source, theme))
        if cached is not None:
            self._store(RenderCompletion(
                request_id, owner, token, True,
                png=cached.png, width=cached.width, height=cached.height,
                from_cache=True,
            ))
            return request_id

        with self._lock:
            self._detached.discard(owner)
        self._requests.put(_Request(request_id, owner, source, theme, token))
        return request_id

    def _store(self, completion: RenderCompletion) -> None:
        with self._lock:
            if completion.owner in self._detached:
                return
            self._completions[completion.owner].append(completion)

    def poll(self, owner: str) -> list[RenderCompletion]:
        with self._lock:
            values = self._completions.pop(str(owner), [])
        return values

    def detach(self, owner: str) -> None:
        owner = str(owner)
        with self._lock:
            self._detached.add(owner)
            self._completions.pop(owner, None)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                request = self._requests.get(timeout=0.2)
            except queue.Empty:
                continue
            if request is None:
                break
            try:
                cached = self._cache.get(self._key(request.source, request.theme))
                if cached is not None:
                    self._store(RenderCompletion(
                        request.request_id, request.owner, request.token, True,
                        png=cached.png, width=cached.width, height=cached.height,
                        from_cache=True,
                    ))
                    continue
                if self._backend is None:
                    self._backend = self._backend_factory()
                result = self._backend.render(request.source, request.theme)
                if not result.get("ok"):
                    self._store(RenderCompletion(
                        request.request_id, request.owner, request.token, False,
                        error=str(result.get("error") or "Mermaid render failed"),
                    ))
                    continue
                try:
                    png = base64.b64decode(result.get("png") or "", validate=True)
                    width = int(result.get("width") or 0)
                    height = int(result.get("height") or 0)
                except Exception as exc:
                    self._store(RenderCompletion(
                        request.request_id, request.owner, request.token, False,
                        error=f"invalid renderer result: {exc}",
                    ))
                    continue
                if (
                    not png.startswith(b"\x89PNG\r\n\x1a\n")
                    or width < 1 or height < 1
                    or width > MAX_DIMENSION or height > MAX_DIMENSION
                    or width * height > MAX_PIXELS
                    or len(png) > MAX_CACHE_BYTES
                ):
                    self._store(RenderCompletion(
                        request.request_id, request.owner, request.token, False,
                        error="renderer result exceeds bounds or is not PNG",
                    ))
                    continue
                self._cache.put(self._key(request.source, request.theme), png, width, height)
                self._store(RenderCompletion(
                    request.request_id, request.owner, request.token, True,
                    png=png, width=width, height=height,
                ))
            except BaseException as exc:
                self._store(RenderCompletion(
                    request.request_id, request.owner, request.token, False,
                    error=str(exc) or type(exc).__name__,
                ))

    def stop(self) -> None:
        if self._stop.is_set():
            return
        self._stop.set()
        self._requests.put(None)
        backend = self._backend
        self._backend = None
        if backend is not None:
            backend.stop()
        self._thread.join(timeout=2)


_SHARED_LOCK = threading.Lock()
_SHARED_SERVICE: MermaidRendererService | None = None


def get_shared_mermaid_renderer() -> MermaidRendererService:
    global _SHARED_SERVICE
    with _SHARED_LOCK:
        if _SHARED_SERVICE is None:
            _SHARED_SERVICE = MermaidRendererService()
        return _SHARED_SERVICE


def stop_shared_mermaid_renderer() -> None:
    global _SHARED_SERVICE
    with _SHARED_LOCK:
        service = _SHARED_SERVICE
        _SHARED_SERVICE = None
    if service is not None:
        service.stop()


atexit.register(stop_shared_mermaid_renderer)
