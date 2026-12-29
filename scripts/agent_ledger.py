#!/usr/bin/env python3
"""Agent Ledger CLI: file intakes and post bookkeeping.

The Agent Ledger is a Google Form whose responses land in a Sheet. A Sheet-bound
Apps Script (apps-script/agent-ledger-hook/) turns some rows into GitHub issues.
This CLI only writes rows; it never runs what a row says.

Usage:
    export AGENT_LEDGER_FORM_URL="https://docs.google.com/forms/d/e/.../viewform"
    python3 scripts/agent_ledger.py new --source Kiro --note "Issue #1: thing is broken"
    python3 scripts/agent_ledger.py post --source Kiro --note "PR #2 open" --link https://github.com/o/r/pull/2
    python3 scripts/agent_ledger.py update --source Kiro --key task-ab12cd34ef56 --status Done --note "finished"
    python3 scripts/agent_ledger.py claim --source Kiro --key task-ab12cd34ef56
    python3 scripts/agent_ledger.py read [--store-file PATH]
    python3 scripts/agent_ledger.py read --live [--status Act]

`new` mints a unique task-<id> key and puts it in the Link field, so two tasks
about the same URL stay distinct under the hook's latest-per-key folding. `post`
keeps the legacy behavior (the --link URL doubles as the key) and warns.
`update`/`claim` post under an existing key (from `new` or `read`).

Set AGENT_LEDGER_SHEET_ID (or pass --sheet-id) and AGENT_LEDGER_TOKEN for
Sheets access. Without a token, --token-file (default GOOGLE_TOKEN_FILE) names
an authorized-user OAuth file, and the CLI mints an access token from it. Issue intakes go to the response tab; claims, updates and
other notes go to Bookkeeping. Only issue intakes can use the Form.

`read` prints the last captured snapshot from the ledger-hook's export: the
Drive file named by AGENT_LEDGER_FILE_ID (fetched with AGENT_LEDGER_TOKEN), or
a local JSONL copy passed with --store-file. Keys are exact; the snapshot lags
live state by the export cadence. `read --live` reads the response and
Bookkeeping tabs of the Sheet directly and folds them to the latest row per key.

On S5, run inside the `remote-terminal-1` Docker container, never on the S5 host.
"""

import argparse
import datetime
import json
import os
import re
import sys
import urllib.parse
import urllib.request
import uuid

FORM_URL = os.environ.get("AGENT_LEDGER_FORM_URL", "")
SHEET_ID = os.environ.get("AGENT_LEDGER_SHEET_ID", "")
FILE_ID = os.environ.get("AGENT_LEDGER_FILE_ID", "")
TOKEN = os.environ.get("AGENT_LEDGER_TOKEN", "")

# Form field entry ids (from the live form's formResponse target).
F_SOURCE = "entry.421540333"
F_STATUS = "entry.910915240"
F_ITEM = "entry.526880121"
F_LINK = "entry.1391612799"

STATUSES = ["Act", "Later", "Needs Okay", "Done"]

SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"
DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"
INTAKE_TAB = "Form Responses 1"
BOOKKEEPING_TAB = "Bookkeeping"
SHEET_RANGE = os.environ.get("AGENT_LEDGER_SHEET_RANGE", f"'{INTAKE_TAB}'!A1")

HEADER_KEYS = {
    "timestamp": "timestamp",
    "agent / source": "source",
    "agent/source": "source",
    "source": "source",
    "status": "status",
    "item / note": "note",
    "item/note": "note",
    "note": "note",
    "link": "link",
}


def post_row(form_url, source, note, status, link, dry_run=False):
    """Submit one Form response. Returns a small dict describing the write."""
    # Preserve existing form behavior: missing link posts as an empty string,
    # never the literal "None".
    fields = {
        F_SOURCE: source,
        F_STATUS: status,
        F_ITEM: note,
        F_LINK: link or "",
    }
    if dry_run:
        return {"dry_run": True, "fields": fields}
    data = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(
        form_url,
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        # Preserve existing behavior: do not consume the response body.
        # The legacy path returned solely based on HTTP status, and reading the
        # body could introduce a new failure mode (e.g., truncated/stalled body).
        return {
            "submitted": resp.status == 200,
            "http_status": resp.status,
            "source": source,
            "note": note,
            "status": status,
            "link": link or None,
        }


def sheet_append_url(sheet_id, range_=SHEET_RANGE):
    """Sheets API values.append URL for the response Sheet."""
    return (
        "%s/%s/values/%s:append?valueInputOption=RAW&insertDataOption=INSERT_ROWS"
        % (
            SHEETS_API,
            urllib.parse.quote(sheet_id, safe=""),
            urllib.parse.quote(range_, safe=""),
        )
    )


def sheet_values_url(sheet_id, range_):
    """Sheets API values.get URL for the response Sheet."""
    return "%s/%s/values/%s?majorDimension=ROWS" % (
        SHEETS_API,
        urllib.parse.quote(sheet_id, safe=""),
        urllib.parse.quote(range_, safe=""),
    )


def align_row(headers, values):
    """Place values under their header names, in the Sheet's column order.

    We require the response Sheet header to include the canonical columns the
    hook expects. If any are missing, fail rather than guessing a column order.
    """
    header_map = {}
    for i, header in enumerate(headers):
        key = HEADER_KEYS.get(str(header).strip().lower())
        if key and key not in header_map:
            header_map[key] = i

    required = ("timestamp", "source", "status", "note", "link")
    missing = [k for k in required if k not in header_map]
    if missing:
        raise ValueError("missing required Sheet columns: %s" % ", ".join(missing))

    row = [""] * len(headers)
    for key in required:
        row[header_map[key]] = values.get(key, "")
    return row


def sheet_append_request(sheet_id, row, token, range_=SHEET_RANGE):
    """Build the authenticated Sheets API append request for one row."""
    body = json.dumps({"values": [row]}).encode()
    return urllib.request.Request(
        sheet_append_url(sheet_id, range_),
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + token,
        },
        method="POST",
    )


def fetch_sheet_values(sheet_id, token, range_):
    """Read a range from the response Sheet with the Drive/Sheets token."""
    req = urllib.request.Request(
        sheet_values_url(sheet_id, range_),
        headers={"Authorization": "Bearer " + token},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        payload = json.loads(resp.read().decode("utf-8", "replace") or "{}")
    return payload.get("values") or []


def access_token(token_path):
    """Mint a fresh access token from the refresh token in an authorized-user file."""
    with open(token_path) as handle:
        info = json.load(handle)
    body = urllib.parse.urlencode(
        {
            "client_id": info["client_id"],
            "client_secret": info["client_secret"],
            "refresh_token": info["refresh_token"],
            "grant_type": "refresh_token",
        }
    ).encode()
    request = urllib.request.Request(
        info.get("token_uri") or DEFAULT_TOKEN_URI, data=body, method="POST"
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        token = json.load(response).get("access_token")
    if not token:
        raise RuntimeError("token refresh returned no access_token")
    return token


def resolve_token(args):
    """--token wins; otherwise mint one from --token-file when it is set."""
    if args.token or not args.token_file:
        return args.token
    return access_token(args.token_file)


def ledger_key(row):
    """The Link, else a task-<id> in the note, else the note."""
    key = (row.get("Link") or "").strip()
    if key:
        return key
    note = (row.get("Item / Note") or "").strip()
    m = re.search(r"task-[a-zA-Z0-9_-]+", note)
    return m.group(0) if m else note


def fold_latest_per_key(rows):
    """Latest row per key wins."""
    folded = {}
    for r in rows:
        folded[ledger_key(r)] = r
    return list(folded.values())


def cmd_read_live(args):
    """Print the live Sheet state. Bookkeeping rows are read after intake rows,
    so a claim or update wins over the intake row with the same key."""
    if not args.sheet_id:
        print(
            json.dumps(
                {"error": "read --live requires AGENT_LEDGER_SHEET_ID or --sheet-id"}
            )
        )
        return 1
    token = resolve_token(args)
    if not token:
        print(
            json.dumps(
                {
                    "error": "read --live requires AGENT_LEDGER_TOKEN, --token, "
                    "GOOGLE_TOKEN_FILE or --token-file"
                }
            )
        )
        return 1
    rows = []
    for tab in (INTAKE_TAB, BOOKKEEPING_TAB):
        values = fetch_sheet_values(args.sheet_id, token, f"'{tab}'")
        if not values:
            print(json.dumps({"error": "empty Agent Ledger tab: " + tab}))
            return 1
        header, *body = values
        rows.extend(dict(zip(header, row)) for row in body)
    items = [
        {
            "key": ledger_key(r),
            "status": r.get("Status", ""),
            "owner": r.get("Agent / Source", ""),
            "updated": r.get("Timestamp", ""),
            "note": r.get("Item / Note", ""),
        }
        for r in fold_latest_per_key(rows)
        if not args.status or r.get("Status") == args.status
    ]
    print(json.dumps({"live": True, "items": items}, indent=2))
    return 0


def is_intake(note, status):
    return status not in ("Done", "Later") and bool(
        re.match(r"\[issue\](?:\s|$)", note.strip())
    )


def append_sheet_row(
    sheet_id,
    source,
    note,
    status,
    link,
    dry_run=False,
    token=None,
    *,
    bookkeeping=False,
):
    """Append one row directly to the Agent Ledger response Sheet.

    Used when a Google Drive connection is available (AGENT_LEDGER_SHEET_ID or
    --sheet-id plus AGENT_LEDGER_TOKEN). The Sheet-bound hook processes direct
    writes the same as Form submissions, so no extra gate checks are needed.
    """
    token = token or TOKEN
    intake = not bookkeeping and is_intake(note, status)
    append_range = SHEET_RANGE if intake else f"'{BOOKKEEPING_TAB}'!A1:F"
    header_range = f"'{INTAKE_TAB if intake else BOOKKEEPING_TAB}'!1:1"
    values = {
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(
            timespec="seconds"
        ),
        "source": source,
        "status": status,
        "note": note,
        "link": link,
    }
    if dry_run:
        return {
            "dry_run": True,
            "sheet_id": sheet_id,
            "url": sheet_append_url(sheet_id, append_range),
            "values": values,
        }
    if not token:
        return {
            "error": "AGENT_LEDGER_TOKEN required for direct Sheet append: set it "
            "to a Drive/Sheets access token."
        }
    header_values = fetch_sheet_values(sheet_id, token, header_range)
    if not header_values or not any(str(h).strip() for h in header_values[0]):
        return {"error": "could not read a non-empty Agent Ledger Sheet header"}
    try:
        row = align_row(header_values[0], values)
    except ValueError as e:
        return {"error": str(e)}
    req = sheet_append_request(sheet_id, row, token, append_range)
    with urllib.request.urlopen(req, timeout=30) as resp:
        payload = json.loads(resp.read().decode("utf-8", "replace") or "{}")
    return {
        "appended": True,
        "sheet_id": sheet_id,
        "row": row,
        "updated_range": (payload.get("updates") or {}).get("updatedRange"),
        "http_status": resp.status,
    }


def load_snapshots(args):
    if args.store_file:
        with open(args.store_file) as f:
            text = f.read()
    else:
        # Default: the ledger-hook's snapshot export in Drive.
        file_id = os.environ.get("AGENT_LEDGER_FILE_ID", "")
        token = os.environ.get("AGENT_LEDGER_TOKEN", "")
        if not file_id or not token:
            print(
                json.dumps(
                    {
                        "error": "live read needs AGENT_LEDGER_TOKEN and "
                        "AGENT_LEDGER_FILE_ID (assistant's own Google "
                        "credential), or --store-file for a local copy"
                    }
                )
            )
            sys.exit(1)
        req = urllib.request.Request(
            "https://www.googleapis.com/drive/v3/files/%s?alt=media" % file_id,
            headers={"Authorization": "Bearer " + token},
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            text = resp.read().decode("utf-8")
    lines = [l for l in text.splitlines() if l.strip()]
    return [json.loads(l) for l in lines if json.loads(l).get("type") == "snapshot"]


def cmd_read(args):
    snaps = load_snapshots(args)
    if not snaps:
        print(json.dumps({"error": "no snapshots in store"}))
        sys.exit(1)
    latest = snaps[-1]
    out = []
    for r in latest["rows"]:
        out.append(
            {
                "key": r["key"],
                "status": r["status"],
                "owner": r.get("owner") or r.get("source"),
                "updated": r.get("updated"),
                "note": r["note"],
            }
        )
    # the store lags live state by the export cadence; warn rather than let
    # stale state read as fresh
    stale = None
    try:
        cap = datetime.datetime.fromisoformat(
            latest["captured_at"].replace("Z", "+00:00")
        )
        age_min = (
            datetime.datetime.now(datetime.timezone.utc) - cap
        ).total_seconds() / 60
        if age_min > 75:
            stale = (
                "snapshot is %d minutes old (export cadence ~60m); state may have changed since"
                % age_min
            )
    except Exception:
        stale = "snapshot timestamp unparsable; freshness unknown"
    result = {"seq": latest["seq"], "captured_at": latest["captured_at"], "items": out}
    if stale:
        result["warning"] = stale
    print(json.dumps(result, indent=2))


def cmd_history(args):
    snaps = load_snapshots(args)
    states = []
    for s in snaps:
        for r in s["rows"]:
            if r["key"] == args.key:
                states.append(
                    {
                        "seq": s["seq"],
                        "captured_at": s["captured_at"],
                        "status": r["status"],
                        "source": r.get("source"),
                        "note": r["note"],
                    }
                )
    if not states:
        print(json.dumps({"error": "key not found", "key": args.key}))
        sys.exit(1)
    print(json.dumps({"key": args.key, "states": states}, indent=2))


def require_container_on_s5():
    """Fail loudly if invoked directly on the S5 host outside Docker."""
    if (
        not os.path.exists("/.dockerenv")
        and os.path.exists("/home/ari/remote-server/docker-compose.yml")
        and os.environ.get("S5_ALLOW_HOST_EXEC") != "1"
    ):
        raise SystemExit(
            "Refusing to run on the S5 host outside Docker. "
            "Run inside remote-terminal-1 instead: "
            "docker exec remote-terminal-1 bash -c 'cd /srv/repos/boomtick && ...'"
        )


def main():
    require_container_on_s5()
    ap = argparse.ArgumentParser(prog="agent_ledger.py")
    ap.add_argument(
        "--form-url", default=__import__("os").environ.get("AGENT_LEDGER_FORM_URL")
    )
    ap.add_argument(
        "--sheet-id", default=__import__("os").environ.get("AGENT_LEDGER_SHEET_ID")
    )
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument(
        "--token",
        default=__import__("os").environ.get("AGENT_LEDGER_TOKEN"),
        help="Drive/Sheets OAuth access token (used for --sheet-id append and read)",
    )
    ap.add_argument(
        "--token-file",
        default=os.environ.get("GOOGLE_TOKEN_FILE"),
        help="authorized-user OAuth file to mint a token from when --token is unset",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add_write(p, need_note=True, need_key=False):
        p.add_argument(
            "--source",
            required=True,
            help="your assistant name (becomes owner on claim)",
        )
        p.add_argument("--status", choices=STATUSES, default=None)
        if need_note:
            p.add_argument("--note", required=True)
        if need_key:
            p.add_argument(
                "--key", required=True, help="URL or task-<id> from 'new'/'read'"
            )
        else:
            p.add_argument("--link", default="")

    add_write(sub.add_parser("post"))
    add_write(sub.add_parser("new"))
    p = sub.add_parser("update")
    add_write(p, need_key=True)
    p = sub.add_parser("claim")
    add_write(p, need_note=False, need_key=True)
    p = sub.add_parser("read")
    p.add_argument("--store-file")
    p.add_argument(
        "--live", action="store_true", help="read the Sheet, not the snapshot"
    )
    p.add_argument("--status", choices=STATUSES, default=None, help="with --live")
    p = sub.add_parser("history")
    p.add_argument("--key", required=True)
    p.add_argument("--store-file")

    args = ap.parse_args()

    if args.cmd == "read" and args.live:
        return cmd_read_live(args)
    if args.cmd == "read" and args.status:
        print(json.dumps({"error": "read --status requires --live"}))
        return 1
    if args.cmd in ("read", "history"):
        (cmd_read if args.cmd == "read" else cmd_history)(args)
        return 0

    # Direct Sheet append takes precedence when a sheet ID is available.
    status = args.status or "Act"
    note = getattr(args, "note", "")
    bookkeeping = args.cmd in ("update", "claim") or not is_intake(note, status)
    if bookkeeping and not args.sheet_id:
        print(
            json.dumps(
                {
                    "error": "Bookkeeping requires AGENT_LEDGER_SHEET_ID or --sheet-id; the intake Form accepts only [issue] submissions."
                }
            )
        )
        return 1
    if args.sheet_id:
        if not args.dry_run:
            args.token = resolve_token(args)
        if args.cmd == "new":
            key = "task-" + uuid.uuid4().hex[:12]
            note = args.note
            if args.link:
                note = note + " Link: " + args.link
            res = append_sheet_row(
                args.sheet_id,
                args.source,
                note,
                args.status or "Act",
                key,
                args.dry_run,
                args.token,
            )
            res["key"] = key
            if args.link:
                res["link"] = args.link
        elif args.cmd == "claim":
            res = append_sheet_row(
                args.sheet_id,
                args.source,
                "claimed by " + args.source,
                "Act",
                args.key,
                args.dry_run,
                args.token,
            )
            res["key"] = args.key
        elif args.cmd == "update":
            res = append_sheet_row(
                args.sheet_id,
                args.source,
                args.note,
                args.status or "Act",
                args.key,
                args.dry_run,
                args.token,
                bookkeeping=True,
            )
            res["key"] = args.key
        else:
            res = append_sheet_row(
                args.sheet_id,
                args.source,
                args.note,
                args.status or "Act",
                args.link,
                args.dry_run,
                args.token,
            )
            if args.link and "://" in args.link:
                res["warning"] = (
                    "the URL doubles as the task key: a second distinct task "
                    "posted with the same URL merges under latest-per-key "
                    "folding. Use 'new --link URL' to mint a unique task-<id> "
                    "key instead."
                )
        print(json.dumps(res))
        return 1 if "error" in res else 0

    if not args.form_url:
        print(
            json.dumps(
                {
                    "error": "form URL or sheet ID required: set AGENT_LEDGER_FORM_URL/AGENT_LEDGER_SHEET_ID or pass --form-url/--sheet-id"
                }
            )
        )
        return 1
    # Submissions only land at /formResponse; accept the shareable /viewform
    # link too and convert it (posting to /viewform answers 405).
    if "/viewform" in args.form_url:
        args.form_url = args.form_url.split("/viewform", 1)[0] + "/formResponse"

    if args.cmd == "new":
        key = "task-" + uuid.uuid4().hex[:12]
        note = args.note
        if args.link:
            note = note + " Link: " + args.link
        res = post_row(
            args.form_url,
            args.source,
            note,
            args.status or "Act",
            key,
            args.dry_run,
        )
        res["key"] = key
        if args.link:
            res["link"] = args.link
    else:
        res = post_row(
            args.form_url,
            args.source,
            args.note,
            args.status or "Act",
            args.link,
            args.dry_run,
        )
        if args.link and "://" in args.link:
            res["warning"] = (
                "the URL doubles as the task key: a second distinct task "
                "posted with the same URL merges under latest-per-key "
                "folding. Use 'new --link URL' to mint a unique task-<id> "
                "key instead."
            )
    print(json.dumps(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
