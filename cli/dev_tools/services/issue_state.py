"""Worktree bootstrap checkpoints stored as durable Git refs."""

import re

from dev_tools.services import worktrees
from dev_tools.utils import run_command


class IssueStateError(Exception):
    """The issue checkpoint cannot be safely read or written."""


def _identity(root, issue):
    origin = run_command(
        ["git", "config", "--get", "remote.origin.url"],
        cwd=root,
        check=False,
        log_on_error=False,
    )
    match = re.fullmatch(
        r"(?:https://github\.com/|ssh://git@github\.com/|git@github\.com:)"
        r"([\w-]+/[\w.-]+?)(?:\.git)?/?",
        origin.stdout.strip(),
        re.ASCII | re.IGNORECASE,
    )
    if origin.returncode or not match:
        raise IssueStateError("Issue checkpoints require a GitHub origin remote.")
    repository = match[1].lower()
    return repository, f"refs/boomtick/issues/{repository}/{issue}/started"


def _read_head(root, ref):
    found = run_command(
        ["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
        cwd=root,
        check=False,
        log_on_error=False,
    )
    if found.returncode not in (0, 1) or found.stderr:
        raise IssueStateError("Cannot read the issue start checkpoint.")
    return found.stdout.strip() if found.returncode == 0 else None


def start(root, issue):
    """Open the managed worktree and preserve the first recorded head."""
    repository, ref = _identity(root, issue)
    head = _read_head(root, ref)
    status = worktrees.create_for_issue(root, issue)
    if status["deps_note"] == "pip install failed":
        raise IssueStateError(status["deps_note"])
    if head is None:
        run_command(
            ["git", "update-ref", ref, status["base_sha"], ""],
            cwd=root,
            check=False,
            log_on_error=False,
        )
        head = _read_head(root, ref)
        if head is None:
            raise IssueStateError("Cannot save the issue start checkpoint.")
    return status, {"repository": repository, "issue": issue, "initial_head": head}


def read_checkpoint(root, issue):
    """Read the original checkpoint without changing repository state."""
    repository, ref = _identity(root, issue)
    head = _read_head(root, ref)
    if head is None:
        return None
    return {"repository": repository, "issue": issue, "initial_head": head}
