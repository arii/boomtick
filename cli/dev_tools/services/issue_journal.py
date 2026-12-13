"""Persist the issue snapshot and workflow state outside the tracked tree."""

import fcntl
import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

from dev_tools.utils import run_command

DIRECTORY = ".td-issue"


class JournalError(ValueError):
    """The issue journal is missing, invalid, or bound to a different issue."""


def _read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise JournalError(f"Cannot read {path.name}: {exc}") from exc


def _write(path, text):
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)


def write_json(path, data):
    """Replace the entire JSON document atomically."""
    _write(path, json.dumps(data, indent=2, sort_keys=True) + "\n")


def fetch_issue(root, repository, number):
    """Read the current GitHub issue without altering the pinned snapshot."""
    result = run_command(
        ["gh", "api", f"repos/{repository}/issues/{number}"],
        cwd=root,
        log_on_error=False,
        check=False,
    )
    if result.returncode:
        raise JournalError(f"Cannot read {repository}#{number} from GitHub.")
    try:
        data = json.loads(result.stdout)
    except ValueError as exc:
        raise JournalError("GitHub did not return an issue document.") from exc
    if (
        not isinstance(data, dict)
        or data.get("number") != number
        or "pull_request" in data
        or not isinstance(data.get("updated_at"), str)
        or not isinstance(data.get("title"), str)
        or "body" not in data
        or not isinstance(data["body"], (str, type(None)))
        or not isinstance(data.get("repository_url"), str)
        or data.get("repository_url", "").rstrip("/").lower().split("/repos/")[-1]
        != repository
    ):
        raise JournalError("GitHub returned an invalid issue identity or revision.")
    body = data["body"] or ""
    return {
        "repository": repository,
        "issue": number,
        "revision": data["updated_at"],
        "title": data["title"],
        "body": body,
        "body_sha256": hashlib.sha256(body.encode()).hexdigest(),
    }


def _ignore_state(root):
    tracked = run_command(["git", "ls-files", "--", DIRECTORY], cwd=root)
    folder = Path(root, DIRECTORY)
    if tracked or folder.is_symlink():
        raise JournalError(
            f"{DIRECTORY} is reserved for untracked issue workflow state."
        )
    exclude = Path(
        root, run_command(["git", "rev-parse", "--git-path", "info/exclude"], cwd=root)
    )
    exclude.parent.mkdir(parents=True, exist_ok=True)
    with exclude.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        handle.seek(0)
        rule = f"/{DIRECTORY}/"
        if rule not in handle.read().splitlines():
            handle.write(f"\n{rule}\n")


def _snapshot(folder):
    snapshot = _read(folder / "snapshot.json")
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("body"), str):
        raise JournalError("Invalid issue snapshot.")
    if (
        snapshot.get("body_sha256")
        != hashlib.sha256(snapshot["body"].encode()).hexdigest()
    ):
        raise JournalError("Issue snapshot body hash does not match its contents.")
    return snapshot


def _digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


@contextmanager
def transaction(root, checkpoint, branch, *, current=None):
    """Load and lock the worktree journal; explicit writes survive interruptions."""
    folder = Path(root, DIRECTORY)
    if current is not None:
        _ignore_state(root)
        folder.mkdir(exist_ok=True)
    elif not folder.is_dir() or folder.is_symlink():
        raise JournalError("Issue journal is missing. Run start-issue first.")
    files = ("journal.lock", "snapshot.json", "journal.json", "checklist.md")
    if any((folder / name).is_symlink() for name in files):
        raise JournalError("Issue state files must not be symlinks.")
    lock_fd = os.open(
        folder / "journal.lock", os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600
    )
    with os.fdopen(lock_fd, "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        snapshot_path = folder / "snapshot.json"
        journal_path = folder / "journal.json"
        if (
            not snapshot_path.exists()
            and current is not None
            and not journal_path.exists()
        ):
            write_json(snapshot_path, current)
        snapshot = _snapshot(folder)
        identity = {
            "version": 1,
            "repository": checkpoint["repository"],
            "issue": checkpoint["issue"],
            "branch": branch,
            "initial_head": checkpoint["initial_head"],
            "snapshot_sha256": _digest(snapshot),
        }
        if any(snapshot.get(key) != identity[key] for key in ("repository", "issue")):
            raise JournalError("Issue snapshot does not match the worktree identity.")
        if not journal_path.exists() and current is not None:
            write_json(
                journal_path, {"identity": identity, "receipts": {}, "submission": None}
            )
        journal = _read(journal_path)
        if not isinstance(journal, dict) or journal.get("identity") != identity:
            raise JournalError(
                "Issue journal identity does not match the snapshot and branch."
            )
        checklist = folder / "checklist.md"
        if not checklist.exists() and current is not None:
            _write(
                checklist,
                f"# {identity['repository']}#{identity['issue']}\n\n"
                "- [ ] Confirm scope and acceptance criteria against the issue snapshot\n"
                "- [ ] Implement and commit\n"
                "- [ ] Run check-issue\n"
                "- [ ] Obtain a settled review receipt\n"
                "- [ ] Submit the verified head\n",
            )
        yield snapshot, journal, journal_path
