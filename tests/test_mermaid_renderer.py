import base64
import time
from pathlib import Path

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
