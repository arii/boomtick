"""Managed worktree operations under <repo>/.worktrees (td parity).

Mirrors ``mcp/src/tools/worktree.*.ts`` + ``createSessionWorktree`` so td
and the MCP tools manage the same worktree set: ``.worktrees/<id>``
checkouts on derived branches, with identical create/list/remove
semantics (id charset, dirty-worktree refusal, prune on remove).
"""

import os
import re
import secrets
import subprocess
import time

from dev_tools.services import local_sessions
from dev_tools.utils import log_warn

WORKTREES_DIR = ".worktrees"
ID_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


class WorktreeError(ValueError):
    """Raised for invalid ids, missing worktrees, or git failures."""


def _git(args, cwd):
    try:
        res = subprocess.run(
            ["git"] + args,
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise WorktreeError(f"git failed: {exc}")
    return res


def default_branch(root):
    """Default branch name from the origin/HEAD symbolic ref.

    Falls back to "main" when origin/HEAD is unset (fresh local repos,
    self-remotes without set-head) so behavior there is unchanged.
    Works in any layout: no paths or branch names are hardcoded.
    """
    res = _git(["symbolic-ref", "refs/remotes/origin/HEAD"], root)
    if res.returncode == 0:
        ref = res.stdout.strip()
        prefix = "refs/remotes/origin/"
        if ref.startswith(prefix) and len(ref) > len(prefix):
            return ref[len(prefix) :]
    return "main"


WARM_LINK_DIRS = ("node_modules", ".venv", "venv", ".agents/skills")


def fast_forward_main_ref(root, branch=None):
    """Fetch the default branch and advance the local ref without checkout.

    ``branch`` defaults to the discovered default branch
    (:func:`default_branch`). Checks all worktrees before updating the
    local ref, so it is current before branching when the default is
    not checked out (#1139 item 6). Refuses to move a diverged branch
    or one checked out elsewhere; uses ``merge --ff-only`` when the
    default is checked out here.
    Returns (updated: bool, note: str).
    """
    branch = branch or default_branch(root)
    remote = f"origin/{branch}"
    local_ref = f"refs/heads/{branch}"
    res = _git(["fetch", "origin", branch], root)
    if res.returncode != 0:
        return False, "fetch failed"
    current = _git(["branch", "--show-current"], root)
    if current.returncode == 0 and current.stdout.strip() == branch:
        status = _git(["status", "--porcelain"], root)
        if status.returncode == 0 and status.stdout.strip():
            return False, "worktree dirty; not fast-forwarding"
        merged = _git(["merge", "--ff-only", remote], root)
        return (
            merged.returncode == 0,
            "fast-forwarded"
            if merged.returncode == 0
            else f"{branch} diverged; not fast-forwarding",
        )
    ancestor = _git(["merge-base", "--is-ancestor", local_ref, remote], root)
    local_missing = _git(["rev-parse", "--verify", local_ref], root)
    if ancestor.returncode == 0 or local_missing.returncode != 0:
        checked = _git(["worktree", "list", "--porcelain"], root)
        if checked.returncode != 0:
            return (
                False,
                f"could not verify checked-out worktrees; {branch} ref not moved",
            )
        if f"branch {local_ref}" in checked.stdout.splitlines():
            return (
                False,
                f"{branch} checked out in another worktree; {branch} ref not moved",
            )
        moved = _git(
            [
                "update-ref",
                local_ref,
                remote,
                local_missing.stdout.strip() or "0" * 40,
            ],
            root,
        )
        return (
            moved.returncode == 0,
            f"fast-forwarded {branch} ref"
            if moved.returncode == 0
            else f"{branch} ref update refused or failed",
        )
    return False, f"{branch} diverged; not fast-forwarding"


def fetch_main(root, branch=None):
    """Fetch origin and fast-forward the default branch when clean.

    Returns (updated: bool, head_sha: str, note: str).
    """
    updated, note = fast_forward_main_ref(root, branch)
    return updated, _head_sha(root), note


def _head_sha(root):
    res = _git(["rev-parse", "HEAD"], root)
    return res.stdout.strip() if res.returncode == 0 else ""


def warm_dependencies(root):
    """Install/sync deps by lockfile hash; returns (synced: bool, note).

    Runs the repo's own installers (pnpm frozen lockfile, pip) when
    the corresponding lockfile exists. Best effort: failures are
    reported, never raised.
    """
    notes = []
    synced = True
    pnpm_lock = os.path.join(root, "pnpm-lock.yaml")
    pkg_lock = os.path.join(root, "package-lock.json")
    requirements = os.path.join(root, "requirements.txt")
    if os.path.isfile(pnpm_lock):
        import subprocess as _sp

        proc = _sp.run(
            ["pnpm", "install", "--frozen-lockfile"],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            notes.append("pnpm install ok")
        else:
            synced = False
            notes.append("pnpm install failed")
    elif os.path.isfile(pkg_lock):
        import subprocess as _sp

        proc = _sp.run(
            ["npm", "ci"], cwd=root, capture_output=True, text=True, check=False
        )
        if proc.returncode == 0:
            notes.append("npm ci ok")
        else:
            synced = False
            notes.append("npm ci failed")
    if os.path.isfile(requirements):
        import subprocess as _sp

        proc = _sp.run(
            ["pip", "install", "-r", "requirements.txt"],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            notes.append("pip install ok")
        else:
            synced = False
            notes.append("pip install failed")
    if not notes:
        notes.append("no lockfiles; nothing to sync")
    return synced, "; ".join(notes)


def link_warm_deps(root, worktree_path):
    """Symlink warm dependency dirs from root into the worktree.

    Returns the list of linked dir names. Skips names that already
    exist in the worktree.
    """
    linked = []
    for name in WARM_LINK_DIRS:
        src = os.path.join(root, name)
        dst = os.path.join(worktree_path, name)
        if not os.path.isdir(src) or os.path.lexists(dst):
            continue
        try:
            parent = os.path.dirname(dst)
            if parent and not os.path.isdir(parent):
                os.makedirs(parent, exist_ok=True)
            os.symlink(src, dst)
            linked.append(name)
        except OSError:
            continue
    return linked


def sanitize_name(name):
    """Branch slug for a worktree name (mirrors TS sanitizeBranchName)."""
    slug = re.sub(r"[^a-z0-9-]+", "-", (name or "").lower()).strip("-")
    return slug


def worktrees_dir(root):
    """Absolute path of the sessions directory for a repo root."""
    return os.path.join(os.path.abspath(root), WORKTREES_DIR)


def _branch_of(path):
    res = _git(["branch", "--show-current"], path)
    if res.returncode == 0 and res.stdout.strip():
        return res.stdout.strip()
    return ""


def _changed_count(path):
    res = _git(["status", "--porcelain"], path)
    if res.returncode != 0:
        return 0
    return sum(1 for line in res.stdout.splitlines() if line.strip())


def _dir_size(path):
    total = 0
    skipped = 0
    for base, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(base, name))
            except OSError:
                # Files can vanish mid-walk; count once, warn once.
                skipped += 1
    if skipped:
        log_warn(f"worktrees: skipped {skipped} unreadable files under {path}")
    return total


def create(root, name=None, base_branch=None):
    """Create a managed worktree; returns (id, path, branch).

    Layout mirrors createSessionWorktree: ``.worktrees/wt-<hex>`` on a
    new branch derived from ``name`` (or the id when unnamed).
    ``base_branch`` of None means the discovered default branch.
    """
    root = os.path.abspath(root)
    worktree_id = "wt-" + secrets.token_hex(4)
    branch = sanitize_name(name) if name else ""
    if not branch:
        branch = worktree_id
    if base_branch is None:
        base_branch = default_branch(root)
    if base_branch == default_branch(root):
        # Best-effort: default branch current before branching
        # (#1139 item 6). Fetch/divergence failures return a note
        # (never raise), so an offline or diverged default cannot
        # break creation.
        fast_forward_main_ref(root, base_branch)
    path = os.path.join(worktrees_dir(root), worktree_id)
    if os.path.exists(path):
        raise WorktreeError(f"Worktree already exists: {path}")
    os.makedirs(worktrees_dir(root), exist_ok=True)
    res = _git(["worktree", "add", path, "-b", branch, base_branch], root)
    if res.returncode != 0:
        raise WorktreeError(f"git worktree add failed: {(res.stderr or '').strip()}")
    return worktree_id, path, branch


def create_for_issue(root, issue_id):
    """Open the issue worktree, creating it from origin only if needed."""
    root = os.path.abspath(root)
    try:
        issue_num = int(str(issue_id))
    except (TypeError, ValueError):
        raise WorktreeError(f"Invalid issue id: {issue_id!r}")
    branch = f"agent/issue-{issue_num}"
    ref = f"refs/heads/{branch}"
    path = os.path.join(worktrees_dir(root), f"issue-{issue_num}")
    listing = _git(["worktree", "list", "--porcelain", "-z"], root)
    if listing.returncode:
        raise WorktreeError(f"git worktree list failed: {listing.stderr.strip()}")
    existing = None
    for record in listing.stdout.split("\0\0"):
        fields = record.split("\0")
        if f"branch {ref}" in fields:
            existing = fields[0].removeprefix("worktree ")
            break
    main_note = "existing issue branch"
    synced, deps_note = False, "dependency sync skipped for existing work"
    if existing:
        if not os.path.isdir(existing):
            raise WorktreeError(f"Registered issue worktree is missing: {existing}")
        path = existing
    else:
        if os.path.lexists(path):
            raise WorktreeError(f"Worktree already exists on another branch: {path}")
        local = _git(["show-ref", "--verify", "--quiet", ref], root)
        if local.returncode not in (0, 1):
            raise WorktreeError(f"git show-ref failed: {local.stderr.strip()}")
        if local.returncode == 0:
            checkout = [branch]
        else:
            remote = _git(["ls-remote", "--exit-code", "origin", ref], root)
            if remote.returncode not in (0, 2):
                raise WorktreeError(f"git ls-remote failed: {remote.stderr.strip()}")
            base = branch if remote.returncode == 0 else default_branch(root)
            origin_ref = f"refs/remotes/origin/{base}"
            fetched = _git(
                ["fetch", "origin", f"+refs/heads/{base}:{origin_ref}"], root
            )
            if fetched.returncode:
                raise WorktreeError(
                    f"git fetch {base} failed: {fetched.stderr.strip()}"
                )
            checkout = ["-b", branch, origin_ref]
            main_note = f"using origin/{base}"
            if base != branch:
                synced, deps_note = warm_dependencies(root)
        os.makedirs(worktrees_dir(root), exist_ok=True)
        res = _git(["worktree", "add", path, *checkout], root)
        if res.returncode:
            raise WorktreeError(f"git worktree add failed: {res.stderr.strip()}")
    head = _head_sha(path)
    if not head or _branch_of(path) != branch:
        raise WorktreeError(f"Cannot verify issue branch {branch} at {path}")
    linked = link_warm_deps(root, path)
    return {
        "worktreeId": f"issue-{issue_num}",
        "path": path,
        "branch": branch,
        "base_sha": head,
        "deps_synced": synced,
        "deps_note": deps_note,
        "main_note": main_note,
        "linked_deps": linked,
    }


def list_worktrees(root):
    """List managed worktrees with branch, age, dirtiness, disk use."""
    base = worktrees_dir(root)
    if not os.path.isdir(base):
        return []
    items = []
    for entry in sorted(os.listdir(base)):
        path = os.path.join(base, entry)
        if not os.path.isdir(path):
            continue
        try:
            age = max(0, int(time.time() - os.path.getmtime(path)))
        except OSError:
            age = 0
        try:
            size = _dir_size(path)
        except OSError:
            size = 0
        items.append(
            {
                "worktreeId": entry,
                "path": path,
                "branch": _branch_of(path),
                "ageSeconds": age,
                "changedFilesCount": _changed_count(path),
                "diskUsageBytes": size,
            }
        )
    return items


def remove(root, worktree_id, force=False):
    """Remove a managed worktree; returns freed bytes (best effort).

    Abandons sessions bound to the removed worktree (single owner: td via
    local_sessions, #1139 item 3), refuses dirty worktrees unless
    ``force``, then unregisters via git and prunes stale metadata.
    """
    if not ID_RE.match(worktree_id or ""):
        raise WorktreeError(f"Invalid worktree id: {worktree_id}")
    root = os.path.abspath(root)
    path = os.path.join(worktrees_dir(root), worktree_id)
    if not os.path.exists(path):
        raise WorktreeError(f"Worktree not found: {worktree_id}")
    if not force:
        status = _git(["status", "--porcelain"], path)
        if status.returncode != 0:
            raise WorktreeError(
                f"Cannot verify worktree {worktree_id} is clean; not removing"
            )
        if status.stdout.strip():
            raise WorktreeError(
                f"Worktree {worktree_id} has uncommitted changes; "
                "pass --force to remove anyway"
            )
    try:
        freed = _dir_size(path)
    except OSError:
        freed = None
    # Keep Git's own dirty-worktree check unless force was explicitly requested.
    args = ["worktree", "remove"]
    if force:
        args.append("--force")
    res = _git(args + [path], root)
    if res.returncode != 0:
        raise WorktreeError(f"git worktree remove failed: {(res.stderr or '').strip()}")
    # Only abandon sessions after Git confirms removal succeeded.
    local_sessions.abandon_sessions_in_worktree(root, path)
    _git(["worktree", "prune"], root)
    return freed
