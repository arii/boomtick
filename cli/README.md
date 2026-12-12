# dev-tools

Developer tooling for the BoomTick repository. The primary entry point is
`td`, but agents should always call `boomtick-mcp` Tier 1 tools first —
`td` is the Tier 2 fallback. See `AGENTS.md` for the full
tool hierarchy.

---

## 🚀 One-Step Setup

```bash
./setup-agent.sh
```

This setup script is now located at the repository root (not symlinked) and handles system tools,
Node.js, pnpm, Python dependencies, Playwright, remote origin configuration,
and git hook registration.

---

## Agent commands

```sh
td schema
td read-issue 123 --repo owner/repo
td search-context "scope verification"
td start-issue 123
td issue-status 123
td validate-spec docs/specs/issue-123.md
td check-issue 123
td review-issue 123 --session-id issue-123-review --max-cost-usd 0.05
td submit-issue 123 --base main --title "Issue change" --approve-push
```

Run write operations only for approved work. The scope spec must be in the
worktree, and review requires it to be committed at a clean HEAD. Current
status describes the existing worktree; it does not track checklist progress.
Run the issue's Verify commands in addition to the deterministic gates.

Use native Git/GitHub for general repository work. Operator jobs are listed by
`python3 -m dev_tools.maintenance --help`; they are not part of the agent
surface. For GitHub reads, configure `GITHUB_TOKEN` through your environment.
