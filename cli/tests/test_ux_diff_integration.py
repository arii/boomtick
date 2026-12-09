"""End-to-end diff verification with local HTTP servers and Chromium."""

from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
import struct
import subprocess
import sys
from threading import Thread

import pytest

CLEAN = """<!doctype html>
<title>Portfolio</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="description" content="Original description">
<meta name="robots" content="index,follow">
<link rel="canonical" href="https://example.com/">
<link rel="icon" href="data:,">
<script type="application/ld+json">{"@graph":[{"@type":["Person","ProfilePage"]}]}</script>
<h1>Portfolio</h1>
<script>navigator.serviceWorker.register('/sw.js').then(registration => {
    if (!registration) console.error('Service worker registration was blocked');
});</script>
"""
WORKER = "self.addEventListener('install', () => {});"
REGRESSED = (
    CLEAN.replace("<title>Portfolio", "<title>Wrong title")
    .replace("<h1>Portfolio</h1>", "<h1>Wrong heading</h1><h1>Extra heading</h1>")
    .replace("index,follow", "noindex")
    .replace("ProfilePage", "WebSite")
    + """
<div style="width:2000px;height:10px"></div>
<img loading="lazy" style="margin-top:220vh" src="/missing.png" alt="Missing">
<script>console.error('new console error'); throw new Error('new page error');</script>
"""
)


class FixtureHandler(SimpleHTTPRequestHandler):
    def log_message(self, _format, *_args):
        pass


@contextmanager
def _serve(directory):
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), partial(FixtureHandler, directory=directory)
    )
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.fixture(scope="module", autouse=True)
def chromium_installed():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as browser:
        if not Path(browser.chromium.executable_path).is_file():
            pytest.skip(
                "Run python -m playwright install chromium for browser integration"
            )


def _run(root, base, head, routes="/"):
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "dev_tools.cli",
            "ux",
            "diff",
            "--base",
            base,
            "--head",
            head,
            "--routes",
            routes,
            "--out",
            str(root / "reports"),
            "--json",
        ],
        text=True,
        capture_output=True,
        timeout=120,
        check=False,
    )
    payload = json.loads(result.stdout)
    return result.returncode, payload.get("data", payload)


def _assert_png(path, width, height):
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">II", data[16:24]) == (width, height)


def test_real_browser_reports_regressions_and_clean_artifacts(tmp_path):
    base_dir, head_dir = tmp_path / "base", tmp_path / "head"
    for directory in (base_dir, head_dir):
        directory.mkdir()
        (directory / "index.html").write_text(CLEAN, encoding="utf-8")
        (directory / "sw.js").write_text(WORKER, encoding="utf-8")
    (base_dir / "available.html").write_text(CLEAN, encoding="utf-8")
    (head_dir / "index.html").write_text(REGRESSED, encoding="utf-8")
    with _serve(base_dir) as base, _serve(head_dir) as head:
        code, report = _run(tmp_path, base, head, "/,/available.html")
        assert code == 1
        assert report["status"] == "error"
        assert len(report["pairs"]) == 4
        for pair in report["pairs"][:2]:
            assert {issue["kind"] for issue in pair["regressions"]} == {
                "horizontal_overflow",
                "broken_images",
                "console_errors",
                "page_errors",
                "seo_change",
            }
            assert pair["seo_diff"]["h1"]["head"] == {
                "count": 2,
                "text": ["Wrong heading", "Extra heading"],
            }
            assert pair["seo_diff"]["json_ld_types"] == {
                "base": ["Person", "ProfilePage"],
                "head": ["Person", "WebSite"],
            }
            assert {
                issue["field"]
                for issue in pair["regressions"]
                if issue["kind"] == "seo_change"
            } == {
                "title",
                "h1",
                "robots",
            }
            assert pair["head"]["broken_images"] == [f"{head}/missing.png"]
        for pair in report["pairs"][2:]:
            assert pair["base"]["http_status"] == 200
            assert pair["head"]["http_status"] == 404
            assert any(issue["kind"] == "http_status" for issue in pair["regressions"])
        assert "horizontal_overflow" in Path(report["markdown_path"]).read_text()
        (head_dir / "index.html").write_text(
            CLEAN.replace("Original description", "Updated description").replace(
                "https://example.com/", "https://example.com/new/"
            ),
            encoding="utf-8",
        )
        code, report = _run(tmp_path, base, head)

    assert code == 0
    assert report["status"] == "success"
    path = Path(report["json_path"])
    assert json.loads(path.read_text()) == report
    assert len(report["pairs"]) == 2
    for pair, (width, height) in zip(report["pairs"], [(1440, 900), (390, 844)]):
        assert pair["regressions"] == []
        assert pair["head"]["console_errors"] == []
        assert pair["seo_diff"]["description"]["head"] == ["Updated description"]
        assert pair["seo_diff"]["canonical"]["head"] == ["https://example.com/new/"]
        for side in ("base", "head"):
            _assert_png(path.parent / pair[side]["screenshot"], width, height)
        _assert_png(path.parent / pair["comparison_screenshot"], width * 2, height)
    assert "Verdict: **success**" in Path(report["markdown_path"]).read_text()


def test_real_browser_fails_on_unreachable_target(tmp_path):
    (tmp_path / "index.html").write_text(CLEAN, encoding="utf-8")
    (tmp_path / "sw.js").write_text(WORKER, encoding="utf-8")
    with _serve(tmp_path) as base, socket.socket() as unavailable:
        unavailable.bind(("127.0.0.1", 0))
        head = f"http://127.0.0.1:{unavailable.getsockname()[1]}"
        code, report = _run(tmp_path, base, head)
    assert code == 1
    assert report["status"] == "error"
    for pair in report["pairs"]:
        assert pair["base"]["http_status"] == 200
        assert pair["head"]["http_status"] is None
        assert pair["comparison_screenshot"] is None
        assert pair["regressions"][0]["kind"] == "capture_error"
        assert pair["regressions"][0]["side"] == "head"
    assert "capture_error" in Path(report["markdown_path"]).read_text()


def test_td_exit_code_matches_clean_report_in_text_mode(tmp_path):
    (tmp_path / "index.html").write_text(CLEAN, encoding="utf-8")
    (tmp_path / "sw.js").write_text(WORKER, encoding="utf-8")
    with _serve(tmp_path) as base, _serve(tmp_path) as head:
        result = subprocess.run(
            [
                "td",
                "ux",
                "diff",
                "--base",
                base,
                "--head",
                head,
                "--routes",
                "/",
                "--out",
                str(tmp_path / "reports"),
                "--no-json",
            ],
            text=True,
            capture_output=True,
            timeout=120,
            check=False,
        )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "UX diff found no regressions." in result.stdout
    report = json.loads(next((tmp_path / "reports").glob("*/report.json")).read_text())
    assert report["status"] == "success"
    assert len(report["pairs"]) == 2
    assert not any(pair["regressions"] for pair in report["pairs"])
