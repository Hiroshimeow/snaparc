import base64
from collections import OrderedDict
from pathlib import Path
import threading
import time

import pytest

from src.gui.mermaid_renderer import (
    MAX_CACHE_BYTES,
    MAX_CACHE_ENTRIES,
    MAX_SOURCE_CHARS,
    MermaidCache,
    MermaidRendererService,
    RenderKey,
    get_shared_mermaid_renderer,
    stop_shared_mermaid_renderer,
)


class FakeBackend:
    def __init__(self):
        self.calls = []
        self.stopped = False

    def render(self, source, theme):
        self.calls.append((source, theme))
        payload = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        )
        return {
            "ok": True,
            "width": 1,
            "height": 1,
            "png": base64.b64encode(payload).decode("ascii"),
        }

    def stop(self):
        self.stopped = True


def _wait(service, owner, timeout=2):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        items = service.poll(owner)
        if items:
            return items
        time.sleep(0.01)
    return []




class PausingOrderedDict(OrderedDict):
    def __init__(self, *args, pause_key=None, observed=None, release=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.pause_key = pause_key
        self.observed = observed or threading.Event()
        self.release = release or threading.Event()

    def get(self, key, default=None):
        value = super().get(key, default)
        if key == self.pause_key and value is not default:
            self.observed.set()
            assert self.release.wait(2), "test coordination timed out"
        return value


def test_cache_get_is_atomic_with_concurrent_put_and_eviction():
    cache = MermaidCache(max_entries=1, max_bytes=1024)
    a = RenderKey("a", "dark", "v", "h")
    b = RenderKey("b", "dark", "v", "h")
    cache.put(a, b"aaa", 1, 1)

    observed = threading.Event()
    release = threading.Event()
    cache._items = PausingOrderedDict(
        cache._items,
        pause_key=a,
        observed=observed,
        release=release,
    )
    errors = []
    result = []

    reader = threading.Thread(
        target=lambda: _capture_call(lambda: cache.get(a), result, errors),
        daemon=True,
    )
    reader.start()
    assert observed.wait(1)

    writer = threading.Thread(
        target=lambda: _capture_call(lambda: cache.put(b, b"bbb", 1, 1), [], errors),
        daemon=True,
    )
    writer.start()
    time.sleep(0.05)
    release.set()
    reader.join(1)
    writer.join(1)

    assert errors == []
    assert result and result[0].png == b"aaa"
    assert cache.entry_count <= 1
    assert cache.byte_size <= 1024


def _capture_call(call, results, errors):
    try:
        results.append(call())
    except BaseException as exc:
        errors.append(exc)


def test_service_submit_is_safe_while_worker_evicts_same_cache_key():
    class GatedBackend(FakeBackend):
        def __init__(self):
            super().__init__()
            self.started = threading.Event()
            self.release = threading.Event()

        def render(self, source, theme):
            self.started.set()
            assert self.release.wait(2), "backend coordination timed out"
            return super().render(source, theme)

    backend = GatedBackend()
    service = MermaidRendererService(backend_factory=lambda: backend)
    a_source = "flowchart TD;A-->B"
    b_source = "flowchart TD;B-->C"
    a_key = service._key(a_source, "dark")
    release = threading.Event()
    try:
        service._cache = MermaidCache(max_entries=1, max_bytes=1024 * 1024)
        png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        )
        service._cache.put(a_key, png, 1, 1)

        observed = threading.Event()
        service._cache._items = PausingOrderedDict(
            service._cache._items,
            pause_key=a_key,
            observed=observed,
            release=release,
        )

        b_request = service.submit("owner-b", b_source, "dark", token="b")
        assert backend.started.wait(1)

        errors = []
        request_ids = []
        submitter = threading.Thread(
            target=lambda: _capture_call(
                lambda: service.submit("owner-a", a_source, "dark", token="a"),
                request_ids,
                errors,
            ),
            daemon=True,
        )
        submitter.start()
        assert observed.wait(1)

        backend.release.set()
        time.sleep(0.05)
        release.set()
        submitter.join(1)

        b_results = _wait(service, "owner-b")
        assert b_results and b_results[0].request_id == b_request
        assert errors == []
        assert len(request_ids) == 1
        a_results = _wait(service, "owner-a")
        assert a_results and a_results[0].request_id == request_ids[0]
        assert service.cache.entry_count <= 1
        assert service.cache.byte_size <= 1024 * 1024
    finally:
        backend.release.set()
        release.set()
        service.stop()

def test_cache_key_includes_source_theme_version_and_bundle_hash():
    cache = MermaidCache(max_entries=4, max_bytes=1024)
    base = RenderKey("flowchart TD;A-->B", "dark", "12.4.0", "abc")
    cache.put(base, b"one", 1, 1)

    assert cache.get(base).png == b"one"
    assert cache.get(RenderKey(base.source, "light", base.version, base.bundle_hash)) is None
    assert cache.get(RenderKey(base.source + " ", base.theme, base.version, base.bundle_hash)) is None
    assert cache.get(RenderKey(base.source, base.theme, "12.4.1", base.bundle_hash)) is None
    assert cache.get(RenderKey(base.source, base.theme, base.version, "def")) is None


def test_cache_evicts_by_entry_and_byte_caps():
    cache = MermaidCache(max_entries=2, max_bytes=7)
    a = RenderKey("a", "dark", "v", "h")
    b = RenderKey("b", "dark", "v", "h")
    c = RenderKey("c", "dark", "v", "h")
    cache.put(a, b"111", 1, 1)
    cache.put(b, b"222", 1, 1)
    assert cache.get(a) is not None  # make a MRU
    cache.put(c, b"333", 1, 1)

    assert cache.get(a) is not None
    assert cache.get(b) is None
    assert cache.get(c) is not None
    assert cache.byte_size <= 7
    assert cache.entry_count <= 2


def test_shared_service_cache_hit_avoids_second_backend_render():
    backend = FakeBackend()
    service = MermaidRendererService(backend_factory=lambda: backend)
    try:
        r1 = service.submit("w1", "flowchart TD;A-->B", "dark", token="r1")
        first = _wait(service, "w1")
        assert [item.request_id for item in first] == [r1]
        assert first[0].ok and first[0].from_cache is False

        r2 = service.submit("w2", "flowchart TD;A-->B", "dark", token="r2")
        second = _wait(service, "w2")
        assert [item.request_id for item in second] == [r2]
        assert second[0].ok and second[0].from_cache is True
        assert backend.calls == [("flowchart TD;A-->B", "dark")]
    finally:
        service.stop()
    assert backend.stopped is True


def test_stop_cancels_injected_slow_render_without_waiting_for_render_timeout():
    import threading

    class SlowBackend:
        def __init__(self):
            self.started = threading.Event()
            self.cancel = threading.Event()
            self.stopped = False

        def render(self, source, theme):
            self.started.set()
            self.cancel.wait(10)
            return {"ok": False, "error": "cancelled"}

        def stop(self):
            self.stopped = True
            self.cancel.set()

    backend = SlowBackend()
    service = MermaidRendererService(backend_factory=lambda: backend)
    service.submit("w1", "flowchart TD;A-->B", "dark", token="slow")
    assert backend.started.wait(1)

    started = time.monotonic()
    service.stop()
    elapsed = time.monotonic() - started

    assert elapsed < 1.0
    assert backend.stopped is True
    assert service._thread.is_alive() is False


def test_detaching_one_owner_does_not_stop_shared_backend():
    backend = FakeBackend()
    service = MermaidRendererService(backend_factory=lambda: backend)
    try:
        service.detach("w1")
        assert backend.stopped is False
        request_id = service.submit("w2", "flowchart TD;A-->B", "light", token="ok")
        results = _wait(service, "w2")
        assert results and results[0].request_id == request_id
    finally:
        service.stop()


def test_source_bound_reports_error_without_backend_call():
    backend = FakeBackend()
    service = MermaidRendererService(backend_factory=lambda: backend)
    try:
        request_id = service.submit("w1", "x" * (MAX_SOURCE_CHARS + 1), "dark", token="too-big")
        results = _wait(service, "w1")
        assert results and results[0].request_id == request_id
        assert results[0].ok is False
        assert "source" in results[0].error.lower()
        assert backend.calls == []
    finally:
        service.stop()


def test_default_caps_match_frozen_plan_contract():
    assert MAX_CACHE_ENTRIES == 16
    assert MAX_CACHE_BYTES == 32 * 1024 * 1024


def test_renderer_assets_are_offline_and_restrictive():
    root = Path("src/vendor/mermaid")
    html = (root / "renderer.html").read_text(encoding="utf-8")
    js = (root / "renderer.js").read_text(encoding="utf-8")
    provenance = (root / "PROVENANCE.json").read_text(encoding="utf-8")

    combined = (html + js).lower()
    assert "https://" not in combined
    assert "http://" not in combined
    assert "connect-src 'none'" in html
    assert "script-src 'self'" in html
    assert "securitylevel:'strict'" in js.replace(" ", "").lower()
    assert "startonload:false" in js.replace(" ", "").lower()
    assert "window.open" in js
    assert "fetch" in js
    assert '"version": "12.4.0"' in provenance
    assert "C0891E4C0413D0710AD193B431D8CBBE9D031636E51C467D11DAA4721BA22094" in provenance


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="native WebView2 evidence is Windows-only")
def test_native_webview2_renders_offline_png():
    from src.gui.mermaid_renderer import SubprocessMermaidBackend

    backend = SubprocessMermaidBackend(timeout=15)
    try:
        result = backend.render("flowchart TD\nA[Start] --> B[Done]", "dark")
    finally:
        backend.stop()

    assert result["ok"] is True
    png = base64.b64decode(result["png"])
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert result["width"] > 10
    assert result["height"] > 10


def test_shared_singleton_returns_same_service_until_stopped():
    first = get_shared_mermaid_renderer()
    second = get_shared_mermaid_renderer()
    try:
        assert first is second
    finally:
        stop_shared_mermaid_renderer()


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="native WebView2 evidence is Windows-only")
def test_native_webview2_malicious_links_render_as_png_only():
    from src.gui.mermaid_renderer import SubprocessMermaidBackend

    source = (
        "flowchart TD\n"
        "A[Safe] --> B[Done]\n"
        "click A \"https://example.com\""
    )
    backend = SubprocessMermaidBackend(timeout=15)
    try:
        result = backend.render(source, "dark")
    finally:
        backend.stop()

    if result["ok"]:
        png = base64.b64decode(result["png"])
        assert png.startswith(b"\x89PNG\r\n\x1a\n")
    else:
        assert result.get("error")
        assert "https://example.com" not in result["error"]
