from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import time

import webview


def _vendor_dir() -> Path:
    return Path(__file__).resolve().parents[1] / "vendor" / "mermaid"


def _emit(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _render_loop(window, timeout: float) -> None:
    if not window.events.loaded.wait(timeout):
        _emit({"ok": False, "error": "renderer load timeout"})
        window.destroy()
        return

    for raw in sys.stdin:
        try:
            request = json.loads(raw)
        except Exception as exc:
            _emit({"ok": False, "error": f"invalid request: {exc}"})
            continue
        if request.get("op") == "stop":
            break
        request_id = str(request.get("id", ""))
        source = str(request.get("source", ""))
        theme = "light" if request.get("theme") == "light" else "dark"
        try:
            window.evaluate_js(
                "window.snaparcMermaidStart(" +
                json.dumps(request_id) + "," +
                json.dumps(source) + "," +
                json.dumps(theme) + ")"
            )
            deadline = time.monotonic() + timeout
            result = None
            while time.monotonic() < deadline:
                raw_result = window.evaluate_js(
                    "JSON.stringify(window.snaparcMermaidTake(" +
                    json.dumps(request_id) + "))"
                )
                if raw_result and raw_result != "null":
                    result = json.loads(raw_result)
                    break
                time.sleep(0.025)
            if result is None:
                result = {"ok": False, "error": "renderer timeout"}
            result["id"] = request_id
            _emit(result)
        except BaseException as exc:
            _emit({"id": request_id, "ok": False, "error": str(exc) or type(exc).__name__})

    try:
        window.destroy()
    except Exception:
        pass


def main() -> int:
    vendor = _vendor_dir()
    html = vendor / "renderer.html"
    if not html.is_file() or not (vendor / "mermaid.min.js").is_file():
        _emit({"ok": False, "error": "vendored Mermaid renderer assets are missing"})
        return 2

    os.environ.setdefault(
        "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS",
        "--disable-background-networking --disable-component-update "
        "--disable-default-apps --disable-sync --metrics-recording-only "
        "--no-first-run --disable-features=msEdgeShopping",
    )
    window = webview.create_window(
        "SnapArc Mermaid Renderer",
        url=html.as_uri(),
        hidden=True,
        width=640,
        height=480,
        resizable=False,
        focus=False,
        text_select=False,
    )
    if window is None:
        _emit({"ok": False, "error": "could not create Mermaid renderer window"})
        return 2
    webview.start(
        _render_loop,
        args=(window, 12.0),
        gui="edgechromium",
        debug=False,
        private_mode=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
