"""Named operator jobs for repository automation, outside the agent CLI."""

import click

from dev_tools.cli import (
    ai_agent,
    cli,
    gates_audit,
    gh_issue,
    gh_pr,
    gh_review,
    mcp_repo,
    ops,
    sessions,
)


JOBS = {
    "audit-code": gates_audit.audit_code_gate,
    "audit-impact": gates_audit.audit_impact_gate,
    "audit-pr": gh_review.audit_pr,
    "config": mcp_repo.config.commands["view"],
    "doctor": ops.doctor,
    "extract-structured": ai_agent.extract,
    "find-overlaps": gh_pr.gh.commands["detect-conflicts"],
    "index-context": sessions.rag_index,
    "initialize": sessions.init_repo,
    "install-workflows": ai_agent.agent_group.commands["install-workflows"],
    "install-mcp": mcp_repo.mcp_install,
    "list-pr-comments": gh_pr.gh.commands["read-pr-comments"],
    "list-pr-reviews": gh_pr.gh.commands["read-pr-reviews"],
    "parse-chatops-comment": gh_issue.parse_comment,
    "plan-aggregation": ai_agent.agent_group.commands["plan-aggregation"],
    "plan-issue-audit": ai_agent.agent_group.commands["plan-issue-audit"],
    "plan-review": ai_agent.agent_group.commands["plan-review"],
    "plan-workflow-audit": ai_agent.agent_group.commands["plan-workflow-audit"],
    "preflight": ops.preflight,
    "pr-diff": gh_pr.pr_diff,
    "resolve-conflicts": gh_pr.resolve_conflicts,
    "resolve-file": gh_pr.resolve,
    "review-pr": ai_agent.review,
    "run-local-agent": ai_agent.run_local,
    "status-board": gh_issue.status_board,
    "suggest-issues": ai_agent.agent_group.commands["suggest"],
    "ux-audit": sessions.ux.commands["audit"],
    "ux-lighthouse": sessions.ux.commands["lighthouse"],
    "ux-screenshots": sessions.ux.commands["screenshots"],
    "validate-github-issue": gh_issue.validate_issue,
    "verify-versions": gh_pr.gh.commands["verify-versions"],
    "warm-context": ops.context_warm,
    "workflow-runs": mcp_repo.workflow_runs,
}


maintenance = click.Group(
    name="maintenance", callback=cli.callback, params=cli.params, commands=JOBS
)


if __name__ == "__main__":
    maintenance.main(obj={})
