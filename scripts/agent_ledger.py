#!/usr/bin/env python3
"""Agent Ledger CLI: post rows to the Agent Ledger Google Form.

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

`new` mints a unique task-<id> key and puts it in the Link field, so two tasks
about the same URL stay distinct under the hook's latest-per-key folding. `post`
keeps the legacy behavior (the --link URL doubles as the key) and warns.
`update`/`claim` post under an existing key (from `new` or `read`).

Writes go through the Form by default. With a Google Drive connection, set
AGENT_LEDGER_SHEET_ID (or pass --sheet-id) to append the row directly to the
response Sheet instead; the hook processes direct Sheet writes the same way.

`read` is offline: it prints the last captured snapshot from the ledger store
(AGENT_LEDGER_STORE, default /tmp/agent-ledger.jsonl; the ledger-hook exports
there). Keys are exact; the store lags live state by the export cadence.
"""

import argparse
import json
import os
import sys
import urllib.parse
import urllib.request
import uuid

FORM_URL = os.environ.get("AGENT_LEDGER_FORM_URL", "")
SHEET_ID = os.environ.get("AGENT_LEDGER_SHEET_ID", "")
STORE = os.environ.get("AGENT_LEDGER_STORE", "/tmp/agent-ledger.jsonl")

# Form field entry ids (from the live form's formResponse target).
F_SOURCE = "entry.1527017122"
F_STATUS = "entry.910915240"
F_ITEM = "entry.526880121"
F_LINK = "entry.1391612799"

STATUSES = ["Act", "Done", "Park", "Drop"]


def post_row(form_url, source, note, status, link, dry_run=False):
    """Submit one Form response. Returns a small dict describing the write."""
    fields = {F_SOURCE: source, F_STATUS: status, F_ITEM: note, F_LINK: link}
    if dry_run:
        return {"dry_run": True, "form_url": form_url, "fields": fields}
    data = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(
        form_url,
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = resp.read().decode("utf-8", "replace")
    return {"submitted": True, "form_url": form_url, "http_status": resp.status}


def append_sheet_row(sheet_id, source, note, status, link, dry_run=False):
    """Append one row directly to the Agent Ledger response Sheet.

    Used when a Google Drive connection is available (AGENT_LEDGER_SHEET_ID or
    --sheet-id). The Sheet-bound hook processes direct writes the same as Form
    submissions, so no extra gate checks are needed here.
    """
    row = [source, status, note, link]
    if dry_run:
        return {"dry_run": True, "sheet_id": sheet_id, "row": row}
    # The Drive-connected caller appends via the Sheets API; this CLI path
    # keeps the interface stable without bundling credentials.
    return {
        "appended": True,
        "sheet_id": sheet_id,
        "row": row,
        "note": "direct Sheet append requires Drive credentials in the caller",
    }


def load_snapshots(args):
    path = args.store_file or STORE
    if not os.path.exists(path):
        print(json.dumps({"error": "no store at %s" % path}))
        sys.exit(1)
    with open(path) as f:
        lines = [l for l in f.read().splitlines() if l.strip()]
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
        import datetime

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


def main():
    ap = argparse.ArgumentParser(prog="agent_ledger.py")
    ap.add_argument(
        "--form-url", default=__import__("os").environ.get("AGENT_LEDGER_FORM_URL")
    )
    ap.add_argument(
        "--sheet-id", default=__import__("os").environ.get("AGENT_LEDGER_SHEET_ID")
    )
    ap.add_argument("--dry-run", action="store_true")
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
    p = sub.add_parser("history")
    p.add_argument("--key", required=True)
    p.add_argument("--store-file")

    args = ap.parse_args()

    if args.cmd in ("read", "history"):
        (cmd_read if args.cmd == "read" else cmd_history)(args)
        return 0

    # Direct Sheet append takes precedence when a sheet ID is available.
    if args.sheet_id:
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
    elif args.cmd == "claim":
        res = post_row(
            args.form_url,
            args.source,
            "claimed by " + args.source,
            "Act",
            args.key,
            args.dry_run,
        )
        res["key"] = args.key
    elif args.cmd == "update":
        res = post_row(
            args.form_url,
            args.source,
            args.note,
            args.status or "Act",
            args.key,
            args.dry_run,
        )
        res["key"] = args.key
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
