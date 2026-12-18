"""Flat issue operations for agents."""

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import click

from dev_tools.commands import (
    gates_audit,
    gates_spec,
    gh_issue,
    gh_pr,
    sessions,
)
from dev_tools.commands.core import cli, err, out
from dev_tools.config import get_config
from dev_tools.services import (
    issue_journal,
    issue_spend,
    issue_state,
    local_sessions,
    submit_pr,
    worktrees,
)
from dev_tools.utils import run_command

ISSUE_BRANCH = re.compile(r"agent/issue-([1-9][0-9]*)")
ISSUE_NUMBER = click.IntRange(min=1)


def git(root, *args):
    return run_command(["git", *args], cwd=root)


def checkout():
    root = git(os.getcwd(), "rev-parse", "--show-toplevel")
    common = git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return root, str(Path(common).parent)


def issue_worktree(issue):
    root, primary = checkout()
    match = ISSUE_BRANCH.fullmatch(git(root, "branch", "--show-current"))
    if issue is None:
        if not match:
            raise click.ClickException(
                "Specify an issue or run inside its managed worktree."
            )
        issue = int(match[1])
    for tree in worktrees.list_worktrees(primary):
        if tree["branch"] == f"agent/issue-{issue}":
            return issue, tree
    if match and int(match[1]) == issue:
        return issue, {"path": root, "branch": match[0]}
    raise click.ClickException(
        f"Issue #{issue} has no managed worktree. Run start-issue first."
    )


def approved_spec(root, issue, spec):
    path = Path(root, spec or f"docs/specs/issue-{issue}.md").resolve()
    if not path.is_relative_to(Path(root).resolve()) or not path.is_file():
        raise click.ClickException(
            "Provide an approved spec file inside the issue worktree."
        )
    git(
        root,
        "ls-files",
        "--error-unmatch",
        "--",
        str(path.relative_to(Path(root).resolve())),
    )
    return path


def checkpoint_for(root, issue):
    checkpoint = issue_state.read_checkpoint(root, issue)
    if checkpoint is None:
        raise issue_journal.JournalError("Run start-issue to initialize the issue.")
    return checkpoint


def exact_head(root, expected=None):
    head = git(root, "rev-parse", "HEAD")
    if (expected and head != expected) or git(root, "status", "--porcelain"):
        raise issue_journal.JournalError(
            "Worktree changed. Commit and check the exact HEAD."
        )
    return head


def check_environment(root):
    plan = Path(root, ".github/check-plan.json")
    runner = Path(root, "scripts/check-plan.py")
    if not plan.is_file() or not runner.is_file():
        raise issue_journal.JournalError(
            "No versioned local CI check plan in the worktree."
        )
    requirements = []
    if Path(root, "cli/requirements-dev.txt").is_file():
        requirements += ["-r", "cli/requirements-dev.txt"]
    if Path(root, "cli/pyproject.toml").is_file():
        requirements += ["-e", "./cli"]
    if Path(root, "tokens-with-taste/pyproject.toml").is_file():
        requirements += ["./tokens-with-taste[test]"]
    venv = Path(root, ".td-issue/venv")
    python = venv / "bin/python" if requirements else Path(sys.executable)
    if requirements:
        if not python.exists():
            run_command([sys.executable, "-m", "venv", str(venv)], cwd=root)
        run_command(
            [
                str(python),
                "-m",
                "pip",
                "install",
                *requirements,
            ],
            cwd=root,
        )
    if Path(root, "pnpm-lock.yaml").is_file():
        run_command(["pnpm", "install", "--frozen-lockfile"], cwd=root)
    env = {
        **os.environ,
        "PATH": str(python.parent) + os.pathsep + os.environ["PATH"],
        "PYTHONPATH": os.pathsep.join(
            str(Path(root, item)) for item in ("cli", "tokens-with-taste")
        ),
    }
    if requirements:
        env["BOOMTICK_CHECK_PYTHON"] = str(python)
    return python, env


def check_plan(root, python, env):
    return run_command(
        [str(python), str(Path(root, "scripts/check-plan.py"))], cwd=root, env=env
    )


def require_receipts(journal, head, names):
    receipts = journal["receipts"]
    for name in names:
        if receipts.get(name, {}).get("head") != head:
            raise issue_journal.JournalError(
                f"Missing or stale {name} receipt for {head}."
            )
    return receipts


@cli.command()
@click.option("--repo", help="Verified local repository root.")
@click.pass_context
def read_repo_context(ctx, repo):
    """Read the local repository context index."""
    root = local_sessions.repo_root_for(repo)
    index = Path(root, ".agent-context.json")
    if not index.is_file():
        err(ctx, f"Repository context index is missing: {index}")
    out(
        ctx,
        "Repository context.",
        data={"root": root, "context": json.loads(index.read_text())},
    )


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
            capture_output=True,
            text=True,
            timeout=30,
        )
    except Exception:
        return False
    if r.returncode != 0:
        return False
    events = [json.loads(x) for x in r.stdout.splitlines() if x.strip()]
    return _push_approval_actor(events) == PUSH_APPROVER


@cli.command()
@click.argument("issue", type=ISSUE_NUMBER)
@click.option("--repo", help="GitHub owner/repository.")
@click.pass_context
def read_issue(ctx, issue, repo):
    """Read one GitHub issue."""
    ctx.invoke(
        gh_issue.issue_view, issue_number_arg=issue, issue_number_opt=None, repo=repo
    )


@cli.command()
@click.argument("pr", type=ISSUE_NUMBER)
@click.option("--repo", help="GitHub owner/repository.")
@click.pass_context
def read_pr(ctx, pr, repo):
    """Read one GitHub pull-request snapshot."""
    ctx.invoke(gh_pr.pr_view, pr_number_arg=pr, pr_number_opt=None, repo=repo)


@cli.command()
@click.argument("query")
@click.option("--repo", help="Local repository root containing the RAG index.")
@click.pass_context
def search_context(ctx, query, repo):
    """Search the repository context index."""
    ctx.invoke(sessions.rag_query, query=query, repo_root=repo, top_k=8)


@cli.command()
@click.argument("file")
@click.pass_context
def validate_spec(ctx, file):
    """Validate an approved design specification."""
    ctx.invoke(gates_spec.validate_issue_spec, file=file, repo_root=None)


@cli.command()
@click.argument("issue", type=ISSUE_NUMBER)
@click.option("--repo", help="Local checkout root.")
@click.pass_context
def start_issue(ctx, issue, repo):
    """Open or resume an issue worktree and save its initial checkpoint."""
    root = local_sessions.repo_root_for(repo) if repo else checkout()[1]
    try:
        status, checkpoint = issue_state.start(root, issue)
        current = issue_journal.fetch_issue(root, checkpoint["repository"], issue)
        with issue_journal.transaction(
            status["path"], checkpoint, status["branch"], current=current
        ) as (snapshot, _, _):
            drift = {
                key: {"snapshot": snapshot[key], "current": current[key]}
                for key in ("revision", "body_sha256", "title")
                if snapshot[key] != current[key]
            }
    except (
        issue_journal.JournalError,
        issue_state.IssueStateError,
        worktrees.WorktreeError,
    ) as exc:
        raise click.ClickException(str(exc)) from exc
    out(
        ctx,
        f"Issue #{issue} worktree ready."
        + (" Issue snapshot drift detected." if drift else ""),
        data={
            "issue": issue,
            **status,
            "checkpoint": checkpoint,
            "snapshot": snapshot,
            "drift": drift,
        },
    )


@cli.command()
@click.argument("issue", type=ISSUE_NUMBER, required=False)
@click.pass_context
def issue_status(ctx, issue):
    """Report an issue's saved checkpoint and live worktree state."""
    number, tree = issue_worktree(issue)
    root = tree["path"]
    try:
        checkpoint = checkpoint_for(root, number)
        head = git(root, "rev-parse", "HEAD")
        dirty = bool(git(root, "status", "--porcelain"))
        with issue_journal.transaction(root, checkpoint, tree["branch"]) as (
            _,
            journal,
            _,
        ):
            receipts = {
                name: {**receipt, "current": not dirty and receipt["head"] == head}
                for name, receipt in journal["receipts"].items()
            }
            submission = journal["submission"]
    except (issue_journal.JournalError, issue_state.IssueStateError) as exc:
        err(ctx, str(exc))
    out(
        ctx,
        f"Worktree for issue #{number}.",
        data={
            "issue": number,
            **tree,
            "head": head,
            "dirty": dirty,
            "checkpoint": checkpoint,
            "receipts": receipts,
            "submission": submission,
        },
    )


@cli.command()
@click.argument("issue", type=ISSUE_NUMBER, required=False)
@click.option("--spec-file", type=click.Path(dir_okay=False))
@click.pass_context
def check_issue(ctx, issue, spec_file):
    """Run the worktree's local CI commands, audit, and scope gates."""
    number, tree = issue_worktree(issue)
    root = tree["path"]
    approved = approved_spec(root, number, spec_file)
    try:
        checkpoint = checkpoint_for(root, number)
        head = exact_head(root)
        worktree_python = Path(root, ".td-issue/venv/bin/python")
        if Path(root, "cli/pyproject.toml").is_file() and sys.executable != str(
            worktree_python
        ):
            with issue_journal.transaction(root, checkpoint, tree["branch"]):
                python, env = check_environment(root)
            args = [str(python), "-m", "dev_tools.cli"]
            if ctx.obj["JSON"]:
                args.append("--json")
            result = subprocess.run(
                [*args, "check-issue", str(number), "--spec-file", str(approved)],
                cwd=root,
                env=env,
                check=False,
            )
            ctx.exit(result.returncode)
        if not Path(root, "cli/pyproject.toml").is_file():
            python, env = check_environment(root)
        else:
            python, env = Path(sys.executable), os.environ
        with issue_spend.account(checkpoint["repository"], number) as (ledger, _):
            ledger.reconcile()
            ledger.spent()
            with issue_journal.transaction(root, checkpoint, tree["branch"]) as (
                _,
                journal,
                path,
            ):
                for name in ("check", "scope"):
                    journal["receipts"].pop(name, None)
                issue_journal.write_json(path, journal)
                spec_digest = hashlib.sha256(approved.read_bytes()).hexdigest()
                checks = {
                    "plan": check_plan(root, python, env),
                    "audit": gates_audit.audit_code(root),
                }
                if checks["audit"]["passed"] is not True:
                    err(ctx, "Audit failed.", data={"checks": checks})
                checks["scope"] = gates_spec.verify_worktree_scope(
                    approved, root, False, number
                )
                if checks["scope"]["passed"] is not True:
                    err(ctx, "Scope check failed.", data={"checks": checks})
                exact_head(root, head)
                if hashlib.sha256(approved.read_bytes()).hexdigest() != spec_digest:
                    raise issue_journal.JournalError(
                        "Spec changed during issue checks."
                    )
                evidence = {"head": head, "spec_sha256": spec_digest}
                journal["receipts"].update(
                    check={**evidence, "audit": checks["audit"]},
                    scope={**evidence, "scope": checks["scope"]},
                )
                issue_journal.write_json(path, journal)
    except (issue_journal.JournalError, issue_state.IssueStateError) as exc:
        err(ctx, str(exc))
    out(
        ctx,
        "Issue checks passed.",
        data={
            "passed": True,
            "issue": number,
            "head": head,
            "worktree": root,
            "checks": checks,
        },
    )


@cli.command()
@click.option("--base", required=True)
@click.option("--head", required=True)
@click.option("--routes", required=True)
@click.pass_context
def diff_ux(ctx, base, head, routes):
    """Compare already-served revisions on the supplied routes."""
    ctx.invoke(sessions.ux_diff, base=base, head=head, routes=routes)


def dispatch_issue(root, ledger, lock, workflow, session_id, max_cost_usd, params):
    if not os.environ.get("TWT_UDS"):
        raise issue_journal.JournalError(
            "Set TWT_UDS to the gateway socket for issue accounting."
        )
    trace_file = ledger.reserve(session_id, max_cost_usd)
    result = subprocess.run(
        ["boomtick-mcp", "--workflow"],
        input=json.dumps(
            {
                "workflow": workflow,
                "parameters": {
                    **params,
                    "worktree": root,
                    "sessionId": session_id,
                    "maxCostUsd": max_cost_usd,
                    "reservationTrace": str(trace_file),
                },
            }
        ),
        capture_output=True,
        text=True,
        check=False,
        cwd=root,
        pass_fds=(lock,),
        env={
            **os.environ,
            "BOOMTICK_REPO_PATH": checkout()[1],
            "BOOMTICK_ISSUE_TRACE_FILE": str(trace_file),
            "TWT_BASE_URL": "http://localhost/v1",
        },
    )
    settled = ledger.reconcile()
    try:
        reply = json.loads(result.stdout)
    except ValueError as exc:
        raise issue_journal.JournalError(
            f"{workflow} returned no valid workflow receipt."
        ) from exc
    if result.returncode or reply.get("status") != "success":
        raise issue_journal.JournalError(reply.get("error") or f"{workflow} failed.")
    return reply, settled


def settled_traces(settled, traces):
    if (
        not traces
        or not settled
        or traces != {row["trace_id"] for row in settled["receipts"]}
        or any(row["billing_status"] != "complete" for row in settled["receipts"])
    ):
        raise issue_journal.JournalError("Missing or unsettled workflow receipts.")


@click.command()
@click.argument("issue", type=ISSUE_NUMBER, required=False)
@click.option("--session-id", required=True)
@click.option("--max-cost-usd", type=click.FloatRange(min=0), required=True)
@click.pass_context
def issue_brief(ctx, issue, session_id, max_cost_usd):
    """Extract a brief for a managed issue under its spend ledger."""
    number, tree = issue_worktree(issue)
    root = tree["path"]
    try:
        checkpoint = checkpoint_for(root, number)
        head = exact_head(root)
        with issue_spend.account(checkpoint["repository"], number) as (ledger, lock):
            ledger.reconcile()
            with issue_journal.transaction(root, checkpoint, tree["branch"]) as (
                snapshot,
                _,
                _,
            ):
                params = {
                    "head": head,
                    "repo": checkpoint["repository"],
                    "issue": number,
                    "snapshot": snapshot,
                }
            reply, settled = dispatch_issue(
                root, ledger, lock, "issue_brief", session_id, max_cost_usd, params
            )
            settled_traces(settled, {reply["result"]["receipt"]["traceId"]})
            if reply["result"]["head"] != head:
                raise issue_journal.JournalError(
                    "Issue brief did not attest the exact HEAD."
                )
            exact_head(root, head)
    except (issue_journal.JournalError, issue_state.IssueStateError) as exc:
        err(ctx, str(exc))
    out(ctx, "Issue brief extracted.", data=reply)


@cli.command()
@click.argument("issue", type=ISSUE_NUMBER, required=False)
@click.option("--spec-file", type=click.Path(dir_okay=False))
@click.option("--session-id", required=True)
@click.option("--max-cost-usd", type=click.FloatRange(min=0), required=True)
@click.pass_context
def review_issue(ctx, issue, spec_file, session_id, max_cost_usd):
    """Review and record settled evidence for the exact, locally checked head."""
    number, tree = issue_worktree(issue)
    root = tree["path"]
    approved = approved_spec(root, number, spec_file)
    try:
        checkpoint = checkpoint_for(root, number)
        head = exact_head(root)
        digest = hashlib.sha256(approved.read_bytes()).hexdigest()
        with issue_spend.account(checkpoint["repository"], number) as (ledger, lock):
            ledger.reconcile()
            with issue_journal.transaction(root, checkpoint, tree["branch"]) as (
                _,
                journal,
                path,
            ):
                receipts = require_receipts(journal, head, ("check", "scope"))
                if receipts["scope"]["spec_sha256"] != digest:
                    raise issue_journal.JournalError(
                        "Check the approved specification before review."
                    )
                journal["receipts"].pop("review", None)
                issue_journal.write_json(path, journal)
            reply, settled = dispatch_issue(
                root,
                ledger,
                lock,
                "verify_and_review",
                session_id,
                max_cost_usd,
                {"head": head, "specFile": os.path.relpath(approved, root)},
            )
            evidence = reply["result"]
            review = evidence["review"]
            traces = {row["traceId"] for row in review["receipts"]}
            settled_traces(settled, traces)
            if (
                evidence["head"] != head
                or evidence["specSha256"] != digest
                or review.get("recommendation") == "Not Approved"
            ):
                raise issue_journal.JournalError(
                    "Review did not produce passing, settled exact-head receipts."
                )
            exact_head(root, head)
            with issue_journal.transaction(root, checkpoint, tree["branch"]) as (
                _,
                journal,
                path,
            ):
                require_receipts(journal, head, ("check", "scope"))
                journal["receipts"]["review"] = {
                    "head": head,
                    "spec_sha256": digest,
                    "session_id": session_id,
                    "cost_usd": settled["cost_usd"],
                    "trace_ids": sorted(traces),
                }
                issue_journal.write_json(path, journal)
    except (issue_journal.JournalError, issue_state.IssueStateError) as exc:
        err(ctx, str(exc))
    out(ctx, "Issue review recorded.", data=reply)


@cli.command()
@click.argument("issue", type=ISSUE_NUMBER, required=False)
@click.option("--title", required=True)
@click.option("--base", required=True)
@click.option("--approve-push", is_flag=True)
@click.pass_context
def submit_issue(ctx, issue, title, base, approve_push):
    """Submit a clean managed issue head as a pull request."""
    if not approve_push:
        raise click.ClickException("Explicit --approve-push is required.")
    number, tree = issue_worktree(issue)
    root = tree["path"]
    if not base or base.startswith("-"):
        raise click.ClickException("Base must be a branch name, not a Git option.")
    if git(root, "status", "--porcelain"):
        raise click.ClickException(
            "Commit and verify the exact issue head before submitting."
        )
    if base != get_config(Path(root, "project_config.json")).base_branch_name:
        raise click.ClickException(
            "Base must match the worktree project configuration."
        )
    try:
        checkpoint = checkpoint_for(root, number)
        head = exact_head(root)
        with issue_spend.account(checkpoint["repository"], number) as (ledger, _):
            ledger.reconcile()
            ledger.spent()
            with issue_journal.transaction(root, checkpoint, tree["branch"]) as (
                snapshot,
                journal,
                path,
            ):
                receipts = require_receipts(journal, head, ("check", "scope", "review"))
                ledger.attest(receipts["review"])
                if len({item["spec_sha256"] for item in receipts.values()}) != 1:
                    raise issue_journal.JournalError(
                        "Receipts do not attest the same specification."
                    )
                submission = journal["submission"]
                if submission is not None and submission["base"] != base:
                    raise issue_journal.JournalError(
                        "Issue submission already targets another base."
                    )
                if (
                    submission is None
                    or submission["head"] != head
                    or not submission.get("url")
                ):
                    journal["submission"] = {
                        "head": head,
                        "branch": tree["branch"],
                        "base": base,
                    }
                    issue_journal.write_json(path, journal)
                    if not _push_approved_by_ari(checkpoint["repository"], number):
                        raise submit_pr.SubmitError(
                            "push not approved: Ari must add the push-approved label to the issue (agents must never add it)"
                        )
                    result = submit_pr.submit(
                        root,
                        title,
                        base=base,
                        draft=False,
                        repo=checkpoint["repository"],
                        issue_text=snapshot["title"] + "\n" + snapshot["body"],
                        issue=number,
                        expected_branch=tree["branch"],
                        expected_head=head,
                    )
                    journal["submission"].update(url=result["url"])
                    issue_journal.write_json(path, journal)
                submission = journal["submission"]
    except (
        issue_journal.JournalError,
        issue_state.IssueStateError,
        submit_pr.SubmitError,
    ) as exc:
        err(ctx, str(exc))
    out(ctx, f"PR submitted: {submission['url']}.", data=submission)
