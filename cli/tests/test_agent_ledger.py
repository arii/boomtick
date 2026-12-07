import io
import json
import os
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import agent_ledger  # noqa: E402

FORM_URL = "https://docs.google.com/forms/d/e/TEST/formResponse"
URL = "https://github.com/org/repo/pull/1"
SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "agent_ledger.py"
LEDGER_ENV = (
    "AGENT_LEDGER_FORM_URL",
    "AGENT_LEDGER_SHEET_ID",
    "AGENT_LEDGER_FILE_ID",
    "AGENT_LEDGER_TOKEN",
)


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


def run_cli_process(argv, env=None):
    """Run the CLI in a clean process so environment tests are isolated."""
    proc_env = os.environ.copy()
    for key in LEDGER_ENV:
        proc_env.pop(key, None)
    if env:
        proc_env.update(env)
    proc = subprocess.run(
        [sys.executable, str(SCRIPT)] + argv,
        capture_output=True,
        text=True,
        env=proc_env,
        check=False,
    )
    out = proc.stdout.strip()
    return proc.returncode, (json.loads(out) if out else {})


def dry(argv):
    rc, res = run_cli(["--form-url", FORM_URL, "--dry-run"] + argv)
    assert rc == 0
    return res


def test_new_with_link_mints_unique_key_and_preserves_url():
    first = dry(
        ["new", "--source", "t", "--note", "[issue] boomtick: task one", "--link", URL]
    )
    second = dry(
        ["new", "--source", "t", "--note", "[issue] boomtick: task two", "--link", URL]
    )
    assert first["key"].startswith("task-")
    assert second["key"].startswith("task-")
    # the whole point: distinct tasks about the same URL get distinct keys
    assert first["key"] != second["key"]
    # the key, not the URL, goes into the Link field; the URL survives in the note
    assert first["fields"]["entry.1391612799"] == first["key"]
    assert URL in first["fields"]["entry.526880121"]
    assert first["link"] == URL


def test_new_without_link_keeps_note_unchanged():
    res = dry(["new", "--source", "t", "--note", "[issue] boomtick: plain task"])
    assert res["key"].startswith("task-")
    assert res["fields"]["entry.526880121"] == "[issue] boomtick: plain task"
    assert res["fields"]["entry.1391612799"] == res["key"]
    assert "link" not in res


def test_post_with_url_link_keeps_legacy_key_but_warns():
    res = dry(
        [
            "post",
            "--source",
            "t",
            "--note",
            "[issue] boomtick: about that PR",
            "--link",
            URL,
        ]
    )
    # legacy identity preserved: the URL is still the key
    assert res["fields"]["entry.1391612799"] == URL
    assert "merges under latest-per-key folding" in res["warning"]
    assert "new --link" in res["warning"]


def test_post_without_link_does_not_warn():
    res = dry(["post", "--source", "t", "--note", "[issue] boomtick: no link"])
    assert "warning" not in res
    assert res["fields"]["entry.1391612799"] == ""


def test_update_and_claim_post_to_bookkeeping_under_the_given_key():
    rc, res = run_cli_process(
        [
            "--sheet-id",
            "SHEET123",
            "--dry-run",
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
    assert rc == 0
    assert "%27Bookkeeping%27" in res["url"]
    assert res["values"]["link"] == URL
    assert res["key"] == URL
    rc, res = run_cli_process(
        [
            "--sheet-id",
            "SHEET123",
            "--dry-run",
            "claim",
            "--source",
            "t",
            "--key",
            "task-abc123def456",
        ]
    )
    assert rc == 0
    assert "%27Bookkeeping%27" in res["url"]
    assert res["values"]["link"] == "task-abc123def456"
    assert res["values"]["status"] == "Act"
    assert res["values"]["note"] == "claimed by t"
    assert res["key"] == "task-abc123def456"


def test_viewform_share_link_converted_to_formresponse(monkeypatch):
    monkeypatch.delenv("AGENT_LEDGER_SHEET_ID", raising=False)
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
            "[issue] boomtick: n",
        ]
    )
    assert rc == 0
    assert captured["form_url"].endswith("/formResponse")


def test_form_field_ids_and_statuses_unchanged():
    # the direct Sheet path must not disturb the existing Form contract
    assert agent_ledger.F_SOURCE == "entry.421540333"
    assert agent_ledger.STATUSES == ["Act", "Later", "Needs Okay", "Done"]


def test_sheet_append_request_targets_sheets_api():
    req = agent_ledger.sheet_append_request(
        "SHEET123", ["ts", "t", "Act", "n", "task-abc"], "tok"
    )
    assert req.get_method() == "POST"
    assert req.full_url.startswith(
        "https://sheets.googleapis.com/v4/spreadsheets/SHEET123/values/%27Form%20Responses%201%27%21A1:append"
    )
    assert "valueInputOption=RAW" in req.full_url
    assert "insertDataOption=INSERT_ROWS" in req.full_url
    assert req.get_header("Authorization") == "Bearer tok"
    assert json.loads(req.data.decode()) == {
        "values": [["ts", "t", "Act", "n", "task-abc"]]
    }


def test_align_row_places_values_under_live_headers():
    headers = ["Timestamp", "Agent / Source", "Status", "Item / Note", "Link"]
    values = {
        "timestamp": "2026-01-01T00:00:00+00:00",
        "source": "t",
        "status": "Act",
        "note": "n",
        "link": "task-abc",
    }
    assert agent_ledger.align_row(headers, values) == [
        "2026-01-01T00:00:00+00:00",
        "t",
        "Act",
        "n",
        "task-abc",
    ]


def test_align_row_errors_if_required_header_missing():
    headers = ["Timestamp", "Agent / Source", "Status", "Item / Note", "Filed"]
    values = {
        "timestamp": "ts",
        "source": "t",
        "status": "Act",
        "note": "n",
        "link": "task-abc",
    }
    try:
        agent_ledger.align_row(headers, values)
        assert False, "expected ValueError"
    except ValueError as e:
        assert "missing required Sheet columns" in str(e)
        assert "link" in str(e)


def test_sheet_id_env_enables_direct_append():
    rc, res = run_cli_process(
        ["--dry-run", "new", "--source", "t", "--note", "direct"],
        {"AGENT_LEDGER_SHEET_ID": "SHEET123"},
    )
    assert rc == 0
    assert res["sheet_id"] == "SHEET123"
    assert res["url"].startswith(
        "https://sheets.googleapis.com/v4/spreadsheets/SHEET123/values/"
    )
    assert res["values"]["source"] == "t"
    assert res["values"]["status"] == "Act"
    assert res["values"]["note"] == "direct"
    assert res["key"].startswith("task-")
    assert res["values"]["link"] == res["key"]


def test_sheet_id_flag_overrides_form_url():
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
    assert res["sheet_id"] == "FLAG123"
    assert "FLAG123" in res["url"]
    assert "form_url" not in res


def test_direct_append_without_token_errors():
    rc, res = run_cli_process(
        ["--sheet-id", "SHEET123", "post", "--source", "t", "--note", "n"]
    )
    assert rc == 1
    assert "AGENT_LEDGER_TOKEN required" in res["error"]


def test_read_prints_store_snapshot(tmp_path):
    store = tmp_path / "ledger.jsonl"
    store.write_text(
        json.dumps(
            {
                "type": "snapshot",
                "seq": 1,
                "captured_at": "2026-01-01T00:00:00Z",
                "rows": [
                    {
                        "key": "task-abc",
                        "status": "Act",
                        "source": "t",
                        "updated": "2026-01-01",
                        "note": "n",
                    }
                ],
            }
        )
        + "\n"
    )
    # read stays snapshot-only: credentials must not turn it into a live read
    rc, res = run_cli_process(
        ["read", "--store-file", str(store)],
        {"AGENT_LEDGER_SHEET_ID": "SHEET123", "AGENT_LEDGER_TOKEN": "tok"},
    )
    assert rc == 0
    assert res["items"][0]["key"] == "task-abc"


def test_no_form_url_and_no_sheet_id_errors():
    rc, res = run_cli_process(
        ["post", "--source", "t", "--note", "[issue] boomtick: n"]
    )
    assert rc == 1
    assert "form URL or sheet ID required" in res["error"]


def test_require_container_on_s5(monkeypatch):
    """Ensure require_container_on_s5 refuses S5 host execution outside Docker."""

    def fake_exists(existing):
        return lambda p: p in existing

    monkeypatch.delenv("S5_ALLOW_HOST_EXEC", raising=False)
    monkeypatch.setattr(
        agent_ledger.os.path,
        "exists",
        fake_exists({"/home/ari/remote-server/docker-compose.yml"}),
    )
    try:
        agent_ledger.require_container_on_s5()
        assert False, "expected SystemExit"
    except SystemExit as e:
        assert "remote-terminal-1" in str(e)

    monkeypatch.setattr(
        agent_ledger.os.path,
        "exists",
        fake_exists({"/.dockerenv", "/home/ari/remote-server/docker-compose.yml"}),
    )
    agent_ledger.require_container_on_s5()

    monkeypatch.setattr(agent_ledger.os.path, "exists", fake_exists(set()))
    agent_ledger.require_container_on_s5()

    monkeypatch.setenv("S5_ALLOW_HOST_EXEC", "1")
    monkeypatch.setattr(
        agent_ledger.os.path,
        "exists",
        fake_exists({"/home/ari/remote-server/docker-compose.yml"}),
    )
    agent_ledger.require_container_on_s5()
