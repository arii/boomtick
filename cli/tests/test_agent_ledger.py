import io
import json
import os
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import agent_ledger  # noqa: E402

FORM_URL = "https://docs.google.com/forms/d/e/TEST/formResponse"
URL = "https://github.com/org/repo/pull/1"


def run_cli(argv):
    """Run agent_ledger.main() with argv, returning (exit_code, result_dict)."""
    buf = io.StringIO()
    old_argv = sys.argv
    sys.argv = ["agent_ledger.py"] + argv
    try:
        with redirect_stdout(buf):
            rc = agent_ledger.main()
    finally:
        sys.argv = old_argv
    out = buf.getvalue().strip()
    return rc, (json.loads(out) if out else {})


def dry(argv):
    rc, res = run_cli(["--form-url", FORM_URL, "--dry-run"] + argv)
    assert rc == 0
    return res


def test_new_with_link_mints_unique_key_and_preserves_url():
    first = dry(["new", "--source", "t", "--note", "task one", "--link", URL])
    second = dry(["new", "--source", "t", "--note", "task two", "--link", URL])
    assert first["key"].startswith("task-")
    assert second["key"].startswith("task-")
    # the whole point: distinct tasks about the same URL get distinct keys
    assert first["key"] != second["key"]
    # the key, not the URL, goes into the Link field; the URL survives in the note
    assert first["fields"]["entry.1391612799"] == first["key"]
    assert URL in first["fields"]["entry.526880121"]
    assert first["link"] == URL


def test_new_without_link_keeps_note_unchanged():
    res = dry(["new", "--source", "t", "--note", "plain task"])
    assert res["key"].startswith("task-")
    assert res["fields"]["entry.526880121"] == "plain task"
    assert res["fields"]["entry.1391612799"] == res["key"]
    assert "link" not in res


def test_post_with_url_link_keeps_legacy_key_but_warns():
    res = dry(["post", "--source", "t", "--note", "about that PR", "--link", URL])
    # legacy identity preserved: the URL is still the key
    assert res["fields"]["entry.1391612799"] == URL
    assert "merges under latest-per-key folding" in res["warning"]
    assert "new --link" in res["warning"]


def test_post_without_link_does_not_warn():
    res = dry(["post", "--source", "t", "--note", "no link"])
    assert "warning" not in res
    assert res["fields"]["entry.1391612799"] == ""


def test_update_and_claim_post_under_the_given_key():
    res = dry(
        [
            "update",
            "--source",
            "t",
            "--note",
            "progress",
            "--key",
            URL,
            "--status",
            "Done",
        ]
    )
    assert res["fields"]["entry.1391612799"] == URL
    assert res["key"] == URL
    res = dry(["claim", "--source", "t", "--key", "task-abc123def456"])
    assert res["fields"]["entry.1391612799"] == "task-abc123def456"
    assert res["fields"]["entry.910915240"] == "Act"
    assert res["fields"]["entry.526880121"] == "claimed by t"
    assert res["key"] == "task-abc123def456"


def test_viewform_share_link_converted_to_formresponse(monkeypatch):
    captured = {}

    def fake_post_row(form_url, source, note, status, link, dry_run):
        captured["form_url"] = form_url
        return {"submitted": True}

    monkeypatch.setattr(agent_ledger, "post_row", fake_post_row)
    rc, _ = run_cli(
        [
            "--form-url",
            "https://docs.google.com/forms/d/e/TEST/viewform?usp=header",
            "post",
            "--source",
            "t",
            "--note",
            "n",
        ]
    )
    assert rc == 0
    assert captured["form_url"].endswith("/formResponse")


def test_sheet_id_env_enables_direct_append(monkeypatch):
    monkeypatch.setenv("AGENT_LEDGER_SHEET_ID", "SHEET123")
    monkeypatch.delenv("AGENT_LEDGER_FORM_URL", raising=False)
    captured = {}

    def fake_append(sheet_id, source, note, status, link, dry_run):
        captured.update(
            sheet_id=sheet_id, source=source, note=note, status=status, link=link
        )
        return {"appended": True}

    monkeypatch.setattr(agent_ledger, "append_sheet_row", fake_append)
    rc, res = run_cli(["--dry-run", "new", "--source", "t", "--note", "direct"])
    assert rc == 0
    assert captured["sheet_id"] == "SHEET123"
    assert res["appended"] is True
    assert res["key"].startswith("task-")


def test_sheet_id_flag_overrides_form_url(monkeypatch):
    monkeypatch.delenv("AGENT_LEDGER_SHEET_ID", raising=False)
    captured = {}

    def fake_append(sheet_id, source, note, status, link, dry_run):
        captured["sheet_id"] = sheet_id
        return {"appended": True}

    monkeypatch.setattr(agent_ledger, "append_sheet_row", fake_append)
    rc, res = run_cli(
        [
            "--form-url",
            FORM_URL,
            "--sheet-id",
            "FLAG123",
            "--dry-run",
            "post",
            "--source",
            "t",
            "--note",
            "n",
        ]
    )
    assert rc == 0
    assert captured["sheet_id"] == "FLAG123"
    assert res["appended"] is True


def test_no_form_url_and_no_sheet_id_errors():
    rc, res = run_cli(["post", "--source", "t", "--note", "n"])
    assert rc == 1
    assert "form URL or sheet ID required" in res["error"]
