# pylint: disable=missing-docstring,line-too-long
"""Tests for td worktree create/list/remove (real git, tmp repos)."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner
from dev_tools.cli import cli
from dev_tools.services import worktrees as wt


def _git(args, cwd):
    subprocess.run(["git"] + args, cwd=cwd, capture_output=True, check=True)


@pytest.fixture()
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(["init", "-q", "-b", "main"], root)
    _git(["config", "user.email", "t@t"], root)
    _git(["config", "user.name", "t"], root)
    (root / "README.md").write_text("hi\n")
    _git(["add", "."], root)
    _git(["commit", "-qm", "init"], root)
    return root


def test_create_named_branch_and_layout(repo):
    wid, path, branch = wt.create(str(repo), "Fix Login Flow")
    assert wid.startswith("wt-")
    assert branch == "fix-login-flow"
    assert path == str(repo / ".worktrees" / wid)
    out = subprocess.run(
        ["git", "branch", "--show-current"],
        cwd=path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert out.stdout.strip() == "fix-login-flow"


def test_create_unnamed_uses_id_as_branch(repo):
    wid, _path, branch = wt.create(str(repo))
    assert branch == wid


def test_create_bad_base_raises(repo):
    with pytest.raises(wt.WorktreeError):
        wt.create(str(repo), "x", base_branch="nope-branch")


def test_list_and_remove_round_trip(repo):
    wid, path, _branch = wt.create(str(repo), "demo")
    items = wt.list_worktrees(str(repo))
    assert [i["worktreeId"] for i in items] == [wid]
    assert items[0]["branch"] == "demo"
    assert items[0]["changedFilesCount"] == 0
    assert items[0]["diskUsageBytes"] > 0
    freed = wt.remove(str(repo), wid)
    assert freed and freed > 0
    assert wt.list_worktrees(str(repo)) == []
    assert not __import__("os").path.exists(path)


def test_remove_refuses_dirty_without_force(repo):
    wid, path, _branch = wt.create(str(repo), "demo")
    with open(f"{path}/dirty.txt", "w", encoding="utf-8") as handle:
        handle.write("x")
    with pytest.raises(wt.WorktreeError, match="uncommitted"):
        wt.remove(str(repo), wid)
    wt.remove(str(repo), wid, force=True)
    assert wt.list_worktrees(str(repo)) == []


def test_remove_rejects_bad_id_and_missing(repo):
    with pytest.raises(wt.WorktreeError, match="Invalid worktree id"):
        wt.remove(str(repo), "../escape")
    with pytest.raises(wt.WorktreeError, match="not found"):
        wt.remove(str(repo), "wt-deadbeef")


def test_sanitize_name():
    assert wt.sanitize_name("Fix Login_Flow!") == "fix-login-flow"
    assert wt.sanitize_name("---") == ""


@pytest.fixture()
def origin_repo(tmp_path):
    root = tmp_path / "origin-repo"
    root.mkdir()
    _git(["init", "-q", "-b", "main"], root)
    _git(["config", "user.email", "t@t"], root)
    _git(["config", "user.name", "t"], root)
    (root / "README.md").write_text("hi\n")
    _git(["add", "."], root)
    _git(["commit", "-qm", "init"], root)
    _git(["remote", "add", "origin", str(root)], root)
    _git(["fetch", "-q", "origin"], root)
    return root


def test_create_for_issue_provisions_branch(origin_repo):
    status = wt.create_for_issue(str(origin_repo), 42)
    assert status["worktreeId"] == "issue-42"
    assert status["branch"] == "agent/issue-42"
    assert status["path"] == str(origin_repo / ".worktrees" / "issue-42")
    out = subprocess.run(
        ["git", "branch", "--show-current"],
        cwd=status["path"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert out.stdout.strip() == "agent/issue-42"
    assert status["base_sha"]
    assert "linked_deps" in status
    assert wt.create_for_issue(str(origin_repo), 42)["path"] == status["path"]


@pytest.fixture()
def leader_repo(tmp_path):
    """Repo whose default branch is not main (mirrors arii/hrm: leader)."""
    root = tmp_path / "leader-repo"
    root.mkdir()
    _git(["init", "-q", "-b", "leader"], root)
    _git(["config", "user.email", "t@t"], root)
    _git(["config", "user.name", "t"], root)
    (root / "README.md").write_text("hi\n")
    _git(["add", "."], root)
    _git(["commit", "-qm", "init"], root)
    _git(["remote", "add", "origin", str(root)], root)
    _git(["fetch", "-q", "origin"], root)
    _git(
        ["symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/leader"],
        root,
    )
    return root


def test_default_branch_discovers_non_main(leader_repo):
    assert wt.default_branch(str(leader_repo)) == "leader"


def test_default_branch_falls_back_to_main(repo):
    assert wt.default_branch(str(repo)) == "main"


def test_create_for_issue_uses_discovered_default_branch(leader_repo):
    status = wt.create_for_issue(str(leader_repo), 7)
    assert status["worktreeId"] == "issue-7"
    base_sha = subprocess.run(
        ["git", "rev-parse", "origin/leader"],
        cwd=str(leader_repo),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert status["base_sha"] == base_sha


def test_create_for_issue_rejects_bad_id(origin_repo):
    with pytest.raises(wt.WorktreeError, match="Invalid issue id"):
        wt.create_for_issue(str(origin_repo), "nope")


def test_link_warm_deps_symlinks_missing_only(tmp_path):
    import os

    root = tmp_path / "root"
    wt_dir = tmp_path / "wt"
    root.mkdir()
    wt_dir.mkdir()
    (root / "venv").mkdir()
    (wt_dir / ".venv").mkdir()
    linked = wt.link_warm_deps(str(root), str(wt_dir))
    assert linked == ["venv"]
    assert os.path.islink(str(wt_dir / "venv"))
    # Second run links nothing new (already exists).
    assert wt.link_warm_deps(str(root), str(wt_dir)) == []


def test_remove_abandons_bound_sessions(repo):
    # #1139 item 3: removal abandons bound sessions via local_sessions
    # (single owner) before unregistering the worktree.
    from unittest.mock import patch
    from dev_tools.services import local_sessions as ls

    wid, path, _branch = wt.create(str(repo), "demo")
    with patch.object(
        ls, "abandon_sessions_in_worktree", return_value=["sess_x"]
    ) as abandon:
        wt.remove(str(repo), wid)
    abandon.assert_called_once_with(str(repo), path)


def test_fetch_main_reports_state(origin_repo):
    _updated, _sha, note = wt.fetch_main(str(origin_repo))
    assert isinstance(note, str) and note


def _clone_to(tmp_path, origin_repo, name):
    work = tmp_path / name
    subprocess.run(
        ["git", "clone", "-q", str(origin_repo), str(work)],
        cwd=str(tmp_path),
        capture_output=True,
        check=True,
    )
    _git(["config", "user.email", "t@t"], work)
    _git(["config", "user.name", "t"], work)
    return work


def _rev(root, ref):
    out = subprocess.run(
        ["git", "rev-parse", ref],
        cwd=str(root),
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip()


def _advance_origin(origin_repo):
    (origin_repo / "bump.txt").write_text("bump\n")
    _git(["add", "."], origin_repo)
    _git(["commit", "-qm", "bump"], origin_repo)


def test_fast_forward_main_ref_without_checkout(tmp_path, origin_repo):
    # #1139 item 6: local main advances through the checked-worktree guard while a feature
    # branch (not main) is checked out; the feature branch is untouched.
    work = _clone_to(tmp_path, origin_repo, "work")
    stale_main = _rev(work, "refs/heads/main")
    _git(["checkout", "-qb", "feature"], work)
    _advance_origin(origin_repo)
    updated, note = wt.fast_forward_main_ref(str(work))
    assert updated is True
    assert _rev(work, "refs/heads/main") == _rev(origin_repo, "HEAD") != stale_main
    assert _rev(work, "HEAD") != _rev(work, "refs/heads/main")
    assert "main ref" in note


def test_fast_forward_main_ref_refuses_diverged(tmp_path, origin_repo):
    work = _clone_to(tmp_path, origin_repo, "work2")
    _git(["checkout", "-qb", "feature"], work)
    _advance_origin(origin_repo)
    (work / "local.txt").write_text("local\n")
    _git(["checkout", "-q", "main"], work)
    _git(["add", "."], work)
    _git(["commit", "-qm", "local-diverged"], work)
    _git(["checkout", "-q", "feature"], work)
    updated, note = wt.fast_forward_main_ref(str(work))
    assert updated is False
    assert "diverged" in note


def test_cli_create_issue(origin_repo, monkeypatch):
    origin_url = "https://github.com/example/checkpoint.git"
    _git(["config", f"url.{origin_repo.as_uri()}.insteadOf", origin_url], origin_repo)
    _git(["remote", "set-url", "origin", origin_url], origin_repo)
    monkeypatch.chdir(origin_repo)
    commands = origin_repo.parent / "bin"
    commands.mkdir()
    gh = commands / "gh"
    issue_json = commands / "issue.json"
    gh.write_text(
        '#!/bin/sh\ncase "$*" in *timeline*) echo eyJldmVudCI6ICJsYWJlbGVkIiwgImFjdG9yIjogImFyaWkiLCAibGFiZWwiOiAicHVzaC1hcHByb3ZlZCJ9 | base64 -d;; "api repos/example/checkpoint/issues/99") cat "$(dirname "$0")/issue.json";; *) exit 2;; esac\n'
    )
    gh.chmod(0o755)
    issue_data = {
        "number": 99,
        "title": "Resume test",
        "body": "Pinned scope",
        "updated_at": "2026-12-12T00:00:00Z",
        "repository_url": "https://api.github.com/repos/example/checkpoint",
    }
    issue_json.write_text(json.dumps(issue_data))
    monkeypatch.setenv("PATH", str(commands), prepend=":")
    runner = CliRunner()
    created = runner.invoke(
        cli,
        [
            "start-issue",
            "99",
            "--repo",
            str(origin_repo),
        ],
    )
    assert created.exit_code == 0, created.output
    payload = json.loads(created.output)
    assert payload["worktreeId"] == "issue-99"
    assert payload["status"] == "success"
    status = runner.invoke(cli, ["issue-status", "99"])
    assert status.exit_code == 0, status.output
    evidence = json.loads(status.output)
    assert evidence["branch"] == "agent/issue-99"
    assert evidence["head"] == payload["base_sha"]
    assert evidence["dirty"] is False
    checkpoint = payload["checkpoint"]
    assert evidence["checkpoint"] == checkpoint
    assert checkpoint["repository"] == "example/checkpoint"
    assert checkpoint["initial_head"] == evidence["head"]

    tree = Path(payload["path"])
    (tree / "README.md").write_text("saved work\n")
    _git(["commit", "-qam", "progress"], tree)
    (tree / "README.md").write_text("unsaved work\n")

    def td(cwd, *args):
        result = subprocess.run(
            [sys.executable, "-m", "dev_tools.cli", "--json", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(result.stdout)

    checklist = tree / ".td-issue" / "checklist.md"
    checklist.write_text("- [x] Keep work across restart\n")
    issue_data.update(body="New scope", updated_at="2026-12-12T01:00:00Z")
    issue_json.write_text(json.dumps(issue_data))
    resumed = td(origin_repo, "start-issue", "99")
    assert set(resumed["drift"]) == {"revision", "body_sha256"}
    assert resumed["snapshot"] == payload["snapshot"]
    assert checklist.read_text() == "- [x] Keep work across restart\n"
    recovered = td(tree, "issue-status")
    assert resumed["path"] == str(tree)
    assert resumed["checkpoint"] == recovered["checkpoint"] == checkpoint
    assert recovered["head"] == resumed["base_sha"] != checkpoint["initial_head"]
    assert recovered["dirty"] is True
    assert (tree / "README.md").read_text() == "unsaved work\n"

    monkeypatch.setenv("XDG_STATE_HOME", str(origin_repo.parent / "state"))
    (tree / "project_config.json").write_text(
        json.dumps(
            {
                "github_repo": "example/checkpoint",
                "vite_base_path": "/",
                "base_branch": "main",
            }
        )
    )
    spec = tree / "scope.md"
    spec.write_text("## Allowed files\n\n- " + chr(96) + "README.md" + chr(96) + "\n")
    source = Path(__file__).resolve().parents[2]
    (tree / "scripts").mkdir()
    (tree / "scripts/check-plan.py").write_bytes(
        (source / "scripts/check-plan.py").read_bytes()
    )
    (tree / ".github").mkdir()
    (tree / ".github/check-plan.json").write_text(
        json.dumps(
            {
                "version": 1,
                "commands": {
                    "verify": [
                        [sys.executable, "-c", "print('integration CI plan executed')"]
                    ]
                },
                "ci_only": {},
            }
        )
    )
    _git(
        [
            "add",
            "project_config.json",
            "scope.md",
            "scripts/check-plan.py",
            ".github/check-plan.json",
        ],
        tree,
    )
    _git(["commit", "-qam", "add check plan and spec"], tree)
    # Keep the worktree's check-plan fixture out of the feature diff under scope.
    _git(["update-ref", "refs/remotes/origin/main", "HEAD"], tree)
    checked = td(tree, "check-issue", "--spec-file", "scope.md")
    assert (
        checked["checks"]["plan"]
        == "[verify] "
        + sys.executable
        + " -c print('integration CI plan executed')\nintegration CI plan executed"
    )

    def refused(*args):
        result = subprocess.run(
            [sys.executable, "-m", "dev_tools.cli", "--json", *args],
            cwd=tree,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 1, result.stdout + result.stderr
        return json.loads(result.stdout)["message"]

    ledger = origin_repo.parent / "state/boomtick/issue-spend/example/checkpoint/99"
    ledger.mkdir(parents=True, exist_ok=True)
    trace = "7a43aa9b-cd41-4a79-9744-5745343aef69"
    (ledger / "pending.traces").write_text(trace + "\n")
    account = ledger / "account.json"
    account.write_text(
        json.dumps(
            {
                "version": 1,
                "repository": "example/checkpoint",
                "issue": 99,
                "pending": {
                    "session": "prior",
                    "reserved_usd": "5",
                    "file": "pending.traces",
                },
                "history": [],
            }
        )
    )
    curl = commands / "curl"
    curl.write_text('#!/bin/sh\ncat "$(dirname "$0")/receipt.json"\n')
    curl.chmod(0o755)
    monkeypatch.setenv("TWT_UDS", "fixture.sock")
    receipt_path = commands / "receipt.json"
    receipt_path.write_text('{"receipts":[]}')
    submit_args = (
        "submit-issue",
        "--title",
        "Integration",
        "--base",
        "main",
        "--approve-push",
    )
    assert "Missing TwT receipt " + trace in refused(*submit_args)
    receipt_path.write_text(
        json.dumps(
            {
                "receipts": [
                    {
                        "trace_id": trace,
                        "session_id": "prior",
                        "billing_status": "unknown_paid_attempt",
                        "cost_complete": False,
                        "upstream_attempts": 1,
                    }
                ]
            }
        )
    )
    review_args = (
        "review-issue",
        "--spec-file",
        "scope.md",
        "--session-id",
        "retry",
        "--max-cost-usd",
        "0",
    )
    assert "Unsettled TwT receipt " + trace in refused(*review_args)
    receipt_path.write_text(
        json.dumps(
            {
                "receipts": [
                    {
                        "trace_id": trace,
                        "session_id": "prior",
                        "billing_status": "complete",
                        "cost_complete": True,
                        "cost_usd": 5,
                        "upstream_attempts": 1,
                    }
                ]
            }
        )
    )
    assert "Issue budget insufficient" in refused(*review_args)
    assert "Issue budget insufficient" in refused(
        "issue-brief", "--session-id", "brief", "--max-cost-usd", "0.02"
    )
    assert json.loads(account.read_text())["history"][0]["cost_usd"] == "5"
    _git(["commit", "--allow-empty", "-qm", "advance HEAD"], tree)
    assert "Missing or stale check receipt" in refused(*submit_args)

    (tree / "README.md").write_text("checked submission\n")
    _git(["commit", "-qam", "Implement checked change"], tree)
    checked = td(tree, "check-issue", "--spec-file", "scope.md")
    review_trace = "f220b612-e147-4890-9dfb-f9f945d241eb"
    mcp = commands / "boomtick-mcp"
    mcp.write_text(
        "#!" + sys.executable + "\n"
        """import json, sys
from pathlib import Path
request = json.load(sys.stdin)
p = request["parameters"]
fixture = Path(__file__).parent
trace = "f220b612-e147-4890-9dfb-f9f945d241eb"
Path(p["reservationTrace"]).write_text(trace + "\\n")
(fixture / "receipt.json").write_text(json.dumps({"receipts": [{
    "trace_id": trace, "session_id": p["sessionId"], "billing_status": "complete",
    "cost_complete": True, "cost_usd": 0.02 if request["workflow"] == "issue_brief" else 0, "upstream_attempts": 1,
}]}))
if request["workflow"] == "issue_brief":
    assert p["snapshot"]["body"] != "New scope"
    print(json.dumps({"status": "success", "result": {"head": p["head"], "receipt": {"traceId": trace}}}))
    sys.exit(0)
print(json.dumps({"status": "success", "result": {
    "head": p["head"], "specSha256": __import__("hashlib").sha256(Path(p["specFile"]).read_bytes()).hexdigest(),
    "review": {"recommendation": "Review Required", "receipts": [{"traceId": trace}]},
}}))
"""
    )
    mcp.chmod(0o755)
    monkeypatch.setenv("XDG_STATE_HOME", str(origin_repo.parent / "second-state"))
    brief_args = ("issue-brief", "--session-id", "brief", "--max-cost-usd", "0.02")
    assert td(tree, *brief_args)["result"]["receipt"]["traceId"] == review_trace
    assert "already recorded" in refused(*brief_args)
    new_account = (
        origin_repo.parent
        / "second-state/boomtick/issue-spend/example/checkpoint/99/account.json"
    )
    assert json.loads(new_account.read_text())["history"][0]["cost_usd"] == "0.02"
    td(tree, *review_args)
    assert td(tree, "issue-status")["receipts"]["review"]["trace_ids"] == [review_trace]
    gh.write_text(
        "#!/bin/sh\n"
        'case "$1 $2" in\n'
        "*timeline*) echo eyJldmVudCI6ICJsYWJlbGVkIiwgImFjdG9yIjogImFyaWkiLCAibGFiZWwiOiAicHVzaC1hcHByb3ZlZCJ9 | base64 -d;;\n"
        ' "pr list") cat "$(dirname "$0")/prs.json";;\n'
        '  "pr create") for arg in "$@"; do [ "$arg" != --draft ] || exit 3; done; '
        '     printf "%s\\n" "https://github.com/example/checkpoint/pull/7"; '
        '     echo create >> "$(dirname "$0")/pr-calls";;\n'
        "  *) exit 2;;\n"
        "esac\n"
    )
    (commands / "prs.json").write_text("[]")
    submitted = td(tree, *submit_args)
    assert submitted["head"] == checked["head"]
    assert submitted["url"] == "https://github.com/example/checkpoint/pull/7"
    # Simulate interruption after GitHub created the PR but before saving its URL.
    journal_path = tree / ".td-issue/journal.json"
    journal = json.loads(journal_path.read_text())
    del journal["submission"]["url"]
    journal_path.write_text(json.dumps(journal))
    (commands / "prs.json").write_text(
        json.dumps(
            [
                {
                    "url": submitted["url"],
                    "isCrossRepository": False,
                    "state": "OPEN",
                    "baseRefName": "main",
                }
            ]
        )
    )
    assert td(tree, *submit_args)["url"] == submitted["url"]
    assert (commands / "pr-calls").read_text().splitlines() == ["create"]

    journal_path.rename(journal_path.with_suffix(".saved"))
    journal_path.symlink_to(journal_path.with_suffix(".saved"))
    result = subprocess.run(
        [sys.executable, "-m", "dev_tools.cli", "--json", "issue-status"],
        cwd=tree,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "Issue state files must not be symlinks." in result.stdout


@pytest.mark.parametrize("dirty", [False, True])
def test_fast_forward_main_ref_preserves_main_in_another_worktree(
    tmp_path, origin_repo, dirty
):
    work = _clone_to(tmp_path, origin_repo, "main-work")
    feature = tmp_path / "feature-work"
    _git(["worktree", "add", "-q", "-b", "feature", str(feature)], work)
    if dirty:
        (work / "README.md").write_text("owner edits\n")
    old_head = _rev(work, "HEAD")
    before_status = subprocess.check_output(["git", "status", "--porcelain"], cwd=work)
    before_files = {p.name: p.read_bytes() for p in work.iterdir() if p.is_file()}
    _advance_origin(origin_repo)
    updated, note = wt.fast_forward_main_ref(str(feature))
    assert updated is False
    assert "checked out in another worktree" in note
    assert _rev(work, "HEAD") == old_head
    assert (
        subprocess.check_output(["git", "status", "--porcelain"], cwd=work)
        == before_status
    )
    assert {
        p.name: p.read_bytes() for p in work.iterdir() if p.is_file()
    } == before_files


def test_fast_forward_main_ref_fails_closed_on_worktree_check(
    tmp_path, origin_repo, monkeypatch
):
    work = _clone_to(tmp_path, origin_repo, "fail-work")
    _git(["checkout", "-qb", "feature"], work)
    old_main = _rev(work, "refs/heads/main")
    _advance_origin(origin_repo)
    real_git = wt._git

    def checked_git(args, root):
        if args[:2] == ["worktree", "list"]:
            return subprocess.CompletedProcess(args, 1, "", "cannot enumerate")
        return real_git(args, root)

    monkeypatch.setattr(wt, "_git", checked_git)
    updated, note = wt.fast_forward_main_ref(str(work))
    assert updated is False
    assert "could not verify" in note
    assert _rev(work, "refs/heads/main") == old_main


def test_fast_forward_main_ref_updates_current_clean_main(tmp_path, origin_repo):
    work = _clone_to(tmp_path, origin_repo, "current-main")
    _advance_origin(origin_repo)
    updated, _note = wt.fast_forward_main_ref(str(work))
    assert updated is True
    assert _rev(work, "HEAD") == _rev(origin_repo, "HEAD")
    assert (work / "bump.txt").read_text() == "bump\n"
    assert subprocess.check_output(["git", "status", "--porcelain"], cwd=work) == b""


def test_remove_refuses_unknown_status_before_effects(repo, monkeypatch):
    wid, path, _branch = wt.create(str(repo), "status-failure")
    dirty = __import__("pathlib").Path(path) / "owner.txt"
    dirty.write_text("unsaved edits\n")
    real_git = wt._git
    calls = []

    def failed_status(args, root):
        calls.append(args)
        if args[:2] == ["status", "--porcelain"]:
            return subprocess.CompletedProcess(args, 1, "", "status unavailable")
        return real_git(args, root)

    def no_abandon(*_args):
        pytest.fail("sessions must not be abandoned on unknown dirtiness")

    monkeypatch.setattr(wt, "_git", failed_status)
    monkeypatch.setattr(wt.local_sessions, "abandon_sessions_in_worktree", no_abandon)
    with pytest.raises(wt.WorktreeError, match="Cannot verify"):
        wt.remove(str(repo), wid)
    assert dirty.read_text() == "unsaved edits\n"
    assert calls == [["status", "--porcelain"]]


def test_remove_rechecks_dirtiness_in_git(repo, monkeypatch):
    wid, path, _branch = wt.create(str(repo), "dirty-race")
    dirty = __import__("pathlib").Path(path) / "owner.txt"
    real_git = wt._git

    def concurrent_edit(args, root):
        if args[:2] == ["worktree", "remove"]:
            assert "--force" not in args
            dirty.write_text("new edits after precheck\n")
        return real_git(args, root)

    def no_abandon(*_args):
        pytest.fail("sessions must remain active when Git refuses removal")

    monkeypatch.setattr(wt.local_sessions, "abandon_sessions_in_worktree", no_abandon)
    monkeypatch.setattr(wt, "_git", concurrent_edit)
    with pytest.raises(wt.WorktreeError, match="git worktree remove failed"):
        wt.remove(str(repo), wid)
    assert dirty.read_text() == "new edits after precheck\n"
