"""Flat issue operations for agents."""

import json
import os
import re
import subprocess
from pathlib import Path

import click

from dev_tools.commands import (
    ai_agent,
    gates_audit,
    gates_spec,
    gh_issue,
    gh_pr,
    ops,
    sessions,
)
from dev_tools.commands.core import cli, err, out
from dev_tools.config import get_config
from dev_tools.services import issue_state, local_sessions, worktrees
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
    return path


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
    except (issue_state.IssueStateError, worktrees.WorktreeError) as exc:
        raise click.ClickException(str(exc)) from exc
    out(
        ctx,
        f"Issue #{issue} worktree ready.",
        data={"issue": issue, **status, "checkpoint": checkpoint},
    )


@cli.command()
@click.argument("issue", type=ISSUE_NUMBER, required=False)
@click.pass_context
def issue_status(ctx, issue):
    """Report an issue's saved checkpoint and live worktree state."""
    number, tree = issue_worktree(issue)
    root = tree["path"]
    try:
        checkpoint = issue_state.read_checkpoint(root, number)
    except issue_state.IssueStateError as exc:
        raise click.ClickException(str(exc)) from exc
    out(
        ctx,
        f"Worktree for issue #{number}.",
        data={
            "issue": number,
            **tree,
            "head": git(root, "rev-parse", "HEAD"),
            "dirty": bool(git(root, "status", "--porcelain")),
            "checkpoint": checkpoint,
        },
    )


@cli.command()
@click.argument("issue", type=ISSUE_NUMBER, required=False)
@click.option("--spec-file", type=click.Path(dir_okay=False))
@click.pass_context
def check_issue(ctx, issue, spec_file):
    """Run preflight, audit, and scope gates in the managed issue worktree."""
    number, tree = issue_worktree(issue)
    root = tree["path"]
    approved = approved_spec(root, number, spec_file)
    previous = os.getcwd()
    try:
        os.chdir(root)
        checks = {
            "preflight": ctx.obj["ORCHESTRATOR"].run_preflight(
                base_branch=get_config().base_branch_name
            )
        }
    finally:
        os.chdir(previous)
    if ops._preflight_has_errors(checks["preflight"]):
        err(ctx, "Preflight failed.", data={"checks": checks})
    checks["audit"] = gates_audit.audit_code(root)
    if checks["audit"]["passed"] is not True:
        err(ctx, "Audit failed.", data={"checks": checks})
    checks["scope"] = gates_spec.verify_worktree_scope(approved, root, False, number)
    if checks["scope"]["passed"] is not True:
        err(ctx, "Scope check failed.", data={"checks": checks})
    out(
        ctx,
        "Issue checks passed.",
        data={"passed": True, "issue": number, "worktree": root, "checks": checks},
    )


@cli.command()
@click.option("--base", required=True)
@click.option("--head", required=True)
@click.option("--routes", required=True)
@click.pass_context
def diff_ux(ctx, base, head, routes):
    """Compare already-served revisions on the supplied routes."""
    ctx.invoke(sessions.ux_diff, base=base, head=head, routes=routes)


@cli.command()
@click.argument("issue", type=ISSUE_NUMBER, required=False)
@click.option("--spec-file", type=click.Path(dir_okay=False))
@click.option("--session-id", required=True)
@click.option("--max-cost-usd", type=click.FloatRange(min=0), required=True)
@click.pass_context
def review_issue(ctx, issue, spec_file, session_id, max_cost_usd):
    """Review the exact issue head using the existing bounded workflow."""
    number, tree = issue_worktree(issue)
    root = tree["path"]
    approved = approved_spec(root, number, spec_file)
    request = {
        "workflow": "verify_and_review",
        "parameters": {
            "head": git(root, "rev-parse", "HEAD"),
            "worktree": root,
            "specFile": os.path.relpath(approved, root),
            "sessionId": session_id,
            "maxCostUsd": max_cost_usd,
        },
    }
    result = subprocess.run(
        ["boomtick-mcp", "--workflow"],
        input=json.dumps(request),
        text=True,
        check=False,
        cwd=root,
        env={**os.environ, "BOOMTICK_REPO_PATH": checkout()[1]},
    )
    ctx.exit(result.returncode)


@cli.command()
@click.argument("issue", type=ISSUE_NUMBER, required=False)
@click.option("--title", required=True)
@click.option("--base", required=True)
@click.option("--approve-push", is_flag=True)
@click.pass_context
def submit_issue(ctx, issue, title, base, approve_push):
    """Submit a clean managed issue head as a draft pull request."""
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
    ctx.invoke(
        ai_agent.submit_pr,
        worktree=root,
        title=title,
        body="",
        base=base,
        draft=True,
        issue_number=number,
        repo=None,
        skip_scope_check=False,
        expected_branch=tree["branch"],
    )
