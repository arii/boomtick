"""Regression tests for UX audit Markdown report and issue draft generation."""

import json

from dev_tools.ux_report import generate_report


def test_generate_report_preserves_colliding_route_slug_drafts(monkeypatch, tmp_path):
    """Colliding normalized route slugs (/a/b vs /a_b) keep separate issue drafts."""
    monkeypatch.chdir(tmp_path)
    results_dir = tmp_path / "artifacts" / "ux-audit" / "results"
    results_dir.mkdir(parents=True)

    fixtures = {
        "slash.json": {
            "route": "/a/b",
            "viewport": "desktop",
            "screenshot": "artifacts/ux-audit/screenshots/a-b-desktop.png",
            "overflow": [{"selector": ".wide-card"}],
        },
        "underscore.json": {
            "route": "/a_b",
            "viewport": "desktop",
            "screenshot": "artifacts/ux-audit/screenshots/a_b-desktop.png",
            "overflow": [{"selector": ".wide-table"}],
        },
    }
    for filename, payload in fixtures.items():
        (results_dir / filename).write_text(
            json.dumps(payload),
            encoding="utf-8",
        )

    generate_report()

    issues_dir = tmp_path / "artifacts" / "ux-audit" / "issues"
    draft_paths = sorted(issues_dir.glob("*.md"))
    assert len(draft_paths) == 2

    draft_contents = [path.read_text(encoding="utf-8") for path in draft_paths]
    assert any(
        "Horizontal Overflow on `/a/b` (desktop)" in content
        and "- Route: /a/b\n- Viewport: desktop" in content
        for content in draft_contents
    )
    assert any(
        "Horizontal Overflow on `/a_b` (desktop)" in content
        and "- Route: /a_b\n- Viewport: desktop" in content
        for content in draft_contents
    )
