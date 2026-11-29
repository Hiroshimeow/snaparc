import hashlib
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_pyinstaller_bundles_mermaid_vendor_assets():
    spec = (ROOT / "SnapArc.spec").read_text(encoding="utf-8")
    assert "src/vendor/mermaid" in spec


def test_main_dispatches_frozen_mermaid_worker_and_stops_shared_renderer():
    source = (ROOT / "main.py").read_text(encoding="utf-8-sig")
    assert "--snaparc-mermaid-worker" in source
    assert "stop_shared_mermaid_renderer" in source


def test_vendored_upstream_mermaid_files_match_provenance_hashes():
    vendor = ROOT / "src/vendor/mermaid"
    provenance = json.loads(
        (vendor / "PROVENANCE.json").read_text(encoding="utf-8")
    )
    for name, expected in provenance["vendored_files"].items():
        actual = hashlib.sha256((vendor / name).read_bytes()).hexdigest().upper()
        assert actual == expected


def test_distribution_notices_include_pinned_mermaid_and_upstream_notice():
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    assert "Mermaid" in notices
    assert "12.4.0" in notices
    assert "src/vendor/mermaid/LICENSE" in notices
    assert "src/vendor/mermaid/THIRD_PARTY_NOTICES" in notices
    assert (ROOT / "src/vendor/mermaid/THIRD_PARTY_NOTICES").is_file()


def test_no_runtime_mermaid_cdn_import_remains():
    paths = [
        ROOT / "src/gui/screenshot_chat/mermaid.py",
        ROOT / "src/vendor/mermaid/renderer.html",
        ROOT / "src/vendor/mermaid/renderer.js",
        ROOT / "src/vendor/mermaid/preview.js",
    ]
    combined = "\n".join(path.read_text(encoding="utf-8") for path in paths).lower()
    assert "cdn.jsdelivr.net" not in combined
    assert "unpkg.com" not in combined
    assert "https://cdn" not in combined
