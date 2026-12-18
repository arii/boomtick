"""Scope-gated PR submission for agent worktrees (td half of the loop).

``submit()`` pushes a worktree branch and opens a PR, refusing when the
changed files fall outside the linked issue's scope (same matching
rules as CI's scope gate via scope_gate.py). No LLM involved:
worktree create -> agent run -> submit-pr is fully deterministic.
"""

import json
import os
import subprocess

from dev_tools.services import local_sessions as ls
from dev_tools.services import scope_gate
from dev_tools.utils import log_warn


class SubmitError(ValueError):
    """Raised for scope violations, empty diffs, or push/PR failures."""


def _run(args, cwd):
    try:
        return subprocess.run(
            args, cwd=cwd, capture_output=True, text=True, check=False
        )
    except OSError as exc:
        raise SubmitError(f"exec failed: {exc}")


def _branch(worktree):
    res = _run(["git", "branch", "--show-current"], worktree)
    return res.stdout.strip() if res.returncode == 0 else ""


def _base_ref(worktree, base):
    remote_ref = f"refs/remotes/origin/{base}"
    probe = _run(["git", "show-ref", "--verify", "--quiet", remote_ref], worktree)
    if probe.returncode == 1:
        # A local-only base has no remote-tracking ref.
        return f"refs/heads/{base}"
    return remote_ref


def changed_vs_base(worktree, base_ref):
    """Committed files on this branch since base (merge-base diff)."""
    res = _run(
        ["git", "diff", "--name-only", "--no-renames", f"{base_ref}...HEAD", "--"],
        worktree,
    )
    if res.returncode != 0:
        raise SubmitError(
            f"Failed to compare {base_ref}...HEAD: {(res.stderr or '').strip()}"
        )
    return [l for l in (res.stdout or "").splitlines() if l.strip()]


PUSH_APPROVED_LABEL = "push-approved"
PUSH_APPROVER = "arii"  # only Ari adds the label; agents must never add it


def _push_approval_actor(events):
    actor = None
    for e in events:
        if e.get("label") != PUSH_APPROVED_LABEL:
            continue
        actor = e.get("actor") if e.get("event") == "labeled" else None
    return actor


def _push_approved_by_ari(repository, issue_number):
    try:
        r = subprocess.run(
            [
                "gh",
                "api",
                f"repos/{repository}/issues/{issue_number}/timeline?per_page=100",
                "--paginate",
                "--jq",
                '.[] | select(.event == "labeled" or .event == "unlabeled") | {event, actor: .actor.login, label: .label.name}',
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise SubmitError(f"push approval check failed: {exc}") from exc
    if r.returncode != 0:
        raise SubmitError(f"push approval check failed: {r.stderr.strip()}")
    try:
        events = [json.loads(x) for x in r.stdout.splitlines() if x.strip()]
        return _push_approval_actor(events) == PUSH_APPROVER
    except ValueError as exc:
        raise SubmitError(
            "push approval check failed: invalid timeline response"
        ) from exc


def submit(
    worktree_path,
    title,
    body="",
    base="main",
    draft=True,
    repo=None,
    issue_text=None,
    skip_scope=False,
    issue=None,
    expected_branch=None,
    expected_head=None,
):
    """Commit, push the worktree branch and open a PR. Returns a dict.

    Uncommitted work is committed first with a fixed agent message
    (mirrors MCP approve-merge's commit step); scope then covers the
    branch diff plus any leftover dirt. When ``issue_text`` is given,
    scope must match the issue (CI rules); violations refuse unless
    ``skip_scope`` (mirrors CI's [skip-scope-check]). Records the PR
    url into session.json when one is present.
    """
    worktree = os.path.abspath(worktree_path)
    if not os.path.exists(os.path.join(worktree, ".git")):
        raise SubmitError(f"Not a git checkout: {worktree_path}")
    branch = _branch(worktree)
    if not branch:
        raise SubmitError("Worktree has no current branch (detached?)")
    if expected_branch is not None and branch != expected_branch:
        raise SubmitError(
            f"Refusing to submit: worktree is on {branch}, request asked for {expected_branch}."
        )
    dirty = [f for f in ls.changed_files(worktree) if f != "session.json"]
    commit_sha = None
    if expected_head is not None:
        head = _run(["git", "rev-parse", "HEAD"], worktree)
        if dirty or head.returncode or head.stdout.strip() != expected_head:
            raise SubmitError("The checked head or worktree changed before submission.")
    if dirty:
        ref = f" (#{issue})" if issue is not None else ""
        commit_sha = _commit(worktree, dirty, f"feat(agent): {title}{ref}")
    base_ref = _base_ref(worktree, base)
    committed = changed_vs_base(worktree, base_ref)
    leftover = [f for f in ls.changed_files(worktree) if f != "session.json"]
    scope_files = sorted(set(committed) | set(leftover))
    if not scope_files:
        raise SubmitError(
            f"No changes to submit (branch matches base: {base_ref}...HEAD)"
        )
    scope = {"checked": False, "allowed": [], "disallowed": [], "skipped": False}
    if issue_text and not skip_scope and not scope_gate.check_override():
        ok, allowed, disallowed = scope_gate.check_scope(
            scope_files, issue_text, root=worktree, issue=issue
        )
        scope.update(
            checked=True, allowed=[f for f, _ in allowed], disallowed=list(disallowed)
        )
        if not ok:
            raise SubmitError(
                "Out-of-scope files for this issue: " + ", ".join(disallowed)
            )
    elif issue_text:
        scope.update(checked=False, skipped=True)
    repo_args = ["--repo", repo] if repo else []
    lookup = _run(
        [
            "gh",
            "pr",
            "list",
            "--head",
            branch,
            "--state",
            "all" if expected_head else "open",
            "--json",
            "url,isCrossRepository,state,baseRefName",
            *repo_args,
        ],
        worktree,
    )
    if lookup.returncode != 0:
        raise SubmitError(f"Failed to find PR for {branch}: {lookup.stderr.strip()}")
    try:
        prs = [pr for pr in json.loads(lookup.stdout) if not pr["isCrossRepository"]]
        urls = [pr["url"] for pr in prs]
        if expected_head and any(
            pr["state"] != "OPEN" or pr["baseRefName"] != base for pr in prs
        ):
            raise SubmitError(
                "The issue branch already has a closed PR or a PR targeting another base."
            )
    except (ValueError, TypeError, KeyError) as exc:
        raise SubmitError(f"Invalid PR lookup for {branch}: {exc}") from exc
    if len(urls) > 1:
        raise SubmitError(f"Multiple open PRs for {branch}")
    if issue is not None and not _push_approved_by_ari(repo, issue):
        raise SubmitError(
            "push not approved: Ari must add the push-approved label to the issue (agents must never add it)"
        )
    refspec = f"{expected_head}:refs/heads/{branch}" if expected_head else branch
    push = _run(["git", "push", "origin", refspec], worktree)
    if push.returncode != 0:
        raise SubmitError(
            f"Failed to push {branch}: "
            f"{(push.stderr or push.stdout or '').strip()[:300]}"
        )
    args = [
        "pr",
        "create",
        "--base",
        base,
        "--head",
        branch,
        "--title",
        title,
        "--body",
        body or "",
    ]
    if draft:
        args.append("--draft")
    if urls:
        url = urls[0]
    else:
        pr = _run(["gh", *args, *repo_args], worktree)
        if pr.returncode != 0:
            raise SubmitError(
                f"Failed to open PR: {(pr.stderr or pr.stdout or '').strip()[:300]}"
            )
        url = pr.stdout.strip().splitlines()
        url = url[-1].strip() if url else ""
    if not url:
        raise SubmitError(f"No PR URL returned for {branch}")
    _record_pr_url(worktree, url)
    return {
        "status": "submitted",
        "url": url,
        "branch": branch,
        "base": base,
        "draft": draft,
        "scope": scope,
        "files": scope_files,
        "commit": commit_sha,
    }


def _existing_scope_files(worktree, files):
    """Scope files that exist on disk or are known to git (incl. deletions).

    Workers routinely delete files (#453 removed a dead module); the
    deleted paths still match the index, but paths matching neither disk
    nor index (phantom scope entries) make plain `git add` fail the whole
    submit. Drop those loudly instead.
    """
    tracked = _run(["git", "ls-files", "-z"], worktree)
    known = set()
    if tracked.returncode == 0:
        known = set((tracked.stdout or "").split("\0"))
    existing, missing = [], []
    for path in files:
        full = os.path.join(worktree, path)
        if os.path.lexists(full) or path in known:
            existing.append(path)
        else:
            missing.append(path)
    return existing, missing


def _commit(worktree, files, message):
    """Stage scope files and commit (mirrors commitPatchHandler)."""
    existing, missing = _existing_scope_files(worktree, files)
    if missing:
        log_warn(
            f"submit_pr: skipping phantom scope paths "
            f"({', '.join(missing)}); not on disk or in git"
        )
    add = _run(["git", "add", "-A", "--"] + existing, worktree)
    if add.returncode != 0:
        raise SubmitError(f"Failed to stage: {(add.stderr or '').strip()[:200]}")
    done = _run(["git", "commit", "-m", message], worktree)
    if done.returncode != 0:
        raise SubmitError(f"Failed to commit: {(done.stderr or '').strip()[:300]}")
    sha = _run(["git", "rev-parse", "HEAD"], worktree)
    return sha.stdout.strip() if sha.returncode == 0 else ""


def _record_pr_url(worktree, url):
    """Best-effort pullRequestUrl stamp on a co-located session.json."""
    path = os.path.join(worktree, "session.json")
    if not url or not os.path.isfile(path):
        return
    try:
        with open(path, encoding="utf-8") as handle:
            session = json.load(handle)
        if not isinstance(session, dict):
            return
        session["pullRequestUrl"] = url
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(session, handle, indent=2)
    except (OSError, ValueError) as e:
        log_warn(f"submit_pr: PR URL record failed for {path}: {e}")
