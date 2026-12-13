"""Issue-scoped TwT reservations and settlement."""

import fcntl
import json
import os
import subprocess
import uuid
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from pathlib import Path

from dev_tools.services.issue_journal import JournalError, write_json

CAP = Decimal("5.00")


def dollars(value):
    """Parse a finite amount without rounding."""
    try:
        amount = Decimal(str(value))
    except InvalidOperation as exc:
        raise JournalError("Invalid TwT dollar amount.") from exc
    if not amount.is_finite() or amount < 0:
        raise JournalError("Invalid TwT dollar amount.")
    return amount


def _receipts(traces):
    socket = os.environ.get("TWT_UDS")
    if not socket:
        raise JournalError("Set TWT_UDS to the gateway socket for issue accounting.")
    result = subprocess.run(
        [
            "curl",
            "-fsS",
            "--max-time",
            "10",
            "--unix-socket",
            socket,
            "-H",
            "Content-Type: application/json",
            "--data-binary",
            "@-",
            "http://localhost/v1/receipts",
        ],
        input=json.dumps({"trace_ids": traces}),
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        raise JournalError("TwT receipt lookup failed; issue spend remains reserved.")
    return {row["trace_id"]: row for row in json.loads(result.stdout)["receipts"]}


class Account:
    """One account survives processes and clones sharing the state directory."""

    def __init__(self, folder, state):
        self.folder = folder
        self.state = state

    def save(self):
        """Persist the account before releasing the lock."""
        write_json(self.folder / "account.json", self.state)

    def reconcile(self):
        """Replace a pending reservation only after all dispatches settle."""
        pending = self.state["pending"]
        if pending is None:
            return None
        traces = (
            (self.folder / pending["file"]).read_text(encoding="utf-8").splitlines()
        )
        try:
            if (
                len(traces) > 1000
                or len(traces) != len(set(traces))
                or any(str(uuid.UUID(trace)) != trace for trace in traces)
            ):
                raise ValueError
        except ValueError as exc:
            raise JournalError(
                "Invalid issue trace journal; reservation remains open."
            ) from exc
        found = _receipts(traces) if traces else {}
        settled = []
        total = Decimal(0)
        for trace in traces:
            row = found.get(trace)
            if not row or row["session_id"] != pending["session"]:
                raise JournalError(
                    f"Missing TwT receipt {trace}; reservation remains open."
                )
            if row["cost_complete"] is True and row["billing_status"] == "complete":
                total += dollars(row["cost_usd"])
            elif row["billing_status"] != "none" or row["upstream_attempts"] != 0:
                raise JournalError(
                    f"Unsettled TwT receipt {trace}; reservation remains open."
                )
            settled.append(row)
        record = {**pending, "cost_usd": str(total), "receipts": settled}
        self.state["history"].append(record)
        self.state["pending"] = None
        self.save()
        self.spent()
        return record

    def spent(self):
        """Total settled spend, refusing any accounting overrun."""
        amounts = [dollars(row["cost_usd"]) for row in self.state["history"]]
        total = sum(amounts, Decimal(0))
        if total > CAP or any(
            cost > dollars(row["reserved_usd"])
            for cost, row in zip(amounts, self.state["history"])
        ):
            raise JournalError("TwT exceeded its reservation. Stop and ask Ari.")
        return total

    def attest(self, review):
        """Ensure a checked review still has authoritative settled dispatch receipts."""
        if not any(
            record["session"] == review["session_id"]
            and record["cost_usd"] == review["cost_usd"]
            and all(row["billing_status"] == "complete" for row in record["receipts"])
            and {row["trace_id"] for row in record["receipts"]}
            == set(review["trace_ids"])
            and review["trace_ids"]
            for record in self.state["history"]
        ):
            raise JournalError("Review receipt is missing from the issue spend ledger.")

    def reserve(self, session, requested):
        """Reserve a bounded workflow total before launching its subprocess."""
        spent = self.spent()
        amount = dollars(requested)
        if self.state["pending"] is not None:
            raise JournalError("Settle the existing reservation before dispatching.")
        if spent >= CAP or amount > CAP - spent:
            raise JournalError(
                f"Issue budget insufficient ({spent} USD of 5 spent). Ask Ari."
            )
        if any(row["session"] == session for row in self.state["history"]):
            raise JournalError(
                "Use a fresh TwT session ID; this session was already recorded."
            )
        path = self.folder / f"{uuid.uuid4()}.traces"
        path.touch(exist_ok=False)
        self.state["pending"] = {
            "session": session,
            "reserved_usd": str(amount),
            "file": path.name,
        }
        self.save()
        return path


@contextmanager
def account(repository, issue):
    """Serialize spend in an account that is not tied to a worktree."""
    home = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    folder = home / "boomtick" / "issue-spend" / repository / str(issue)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (folder / "account.lock").open("a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = folder / "account.json"
        state = (
            json.loads(path.read_text(encoding="utf-8"))
            if path.exists()
            else {
                "version": 1,
                "repository": repository,
                "issue": issue,
                "pending": None,
                "history": [],
            }
        )
        if (state.get("version"), state.get("repository"), state.get("issue")) != (
            1,
            repository,
            issue,
        ):
            raise JournalError("Issue spend ledger identity or version did not match.")
        yield Account(folder, state), lock.fileno()
