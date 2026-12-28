# AGENTS.md — Technical Agent Operating Protocol

This document is the primary contract and tool protocol for AI agents operating within this repository.

> **Only always-read instruction file.** CLAUDE.md and .github/copilot-instructions.md are pointers to this file. Everything else (.agents/AGENT_CONTRACT.md, .agents/INSTRUCTION_LAYERS.md, .agents/skills/, .agents/workflows/, docs/) is on demand: read only the piece a task needs. Audit/review rules live in .agents/workflows/; read them only for audit/review tasks.
>
> **Local notes:** if .agent-local.md exists at the repo root, read it after this file. It is untracked and gitignored; never commit it.
>
> **Dev container:** .devcontainer/devcontainer.json is the canonical environment (Node 24, Python 3.12, pnpm, gh, Docker-in-Docker). Post-create installs dependencies and runs pnpm agent:prime once. Outside the dev container, run pnpm agent:prime once per session; do not rerun unless the checkout/context is stale.

---

## 1. Tool Hierarchy & MCP Protocol

Agent tooling in this repository is structured into three tiers:

- **Tier 1 (MCP Protocol - Primary Interface):** When agents run in MCP-compliant hosts (e.g. Claude Code, Cursor, Antigravity CLI), connect to `boomtick-mcp` via `npx @arii/boomtick-mcp` or stdio configuration (`command: "boomtick-mcp"`). Use strongly typed MCP tools for all codebase auditing, PR analysis, and review workflows.
- **Tier 2 (`td` CLI - Secondary/Scripting Interface):** Python analytical CLI in `cli/`. Use `td` for local scripting, automated workflow execution, or as a direct fallback when MCP transport is unavailable.
- **Tier 3 (Raw Shell Commands - Fallback/Execution):** Low-level shell execution (`git`, `pnpm`, `pytest`) for file modifications, build steps, or execution environments.

### Agent tools

Use `td schema` for the complete flat CLI and MCP `tools/list` for tool schemas.
The MCP names use underscores and the CLI names use hyphens:

- Read: `read_repo_context`, `read_issue`, `read_pr`, `search_context`.
- Issue work: `validate_spec`, `start_issue`, `issue_status`, `check_issue`.
- Evidence and submission: `diff_ux`, `review_issue`, `submit_issue`. Push approval is the `push-approved` label on the issue, added only by Ari (`arii`); agents must never add that label or self-approve, and `approvePush` alone is not approval — `submit_issue` verifies the label was added by `arii`.

Use native Git and GitHub for operations outside these tools, including CI logs,
GitHub issue edits and merges. Repo maintenance and CI jobs use
`python3 -m dev_tools.maintenance`; these are not agent tools.

## 2. MCP Configuration & Registration Instructions

### Automated Configuration Helper

Agents or developers can run the automated configuration helper via `td`:

```bash
python3 -m dev_tools.maintenance install-mcp
```

This command automatically detects installed agent hosts (Antigravity CLI, Claude Code, Cursor, VS Code / Codex) and registers `boomtick-mcp` into their respective configuration files.

### Configuration Snippets by Host

#### Google Antigravity CLI
Config path: `~/.gemini/antigravity-cli/settings.json` or `.gemini/settings.json`

```json
{
  "mcpServers": {
    "boomtick": {
      "command": "boomtick-mcp"
    }
  }
}
```

#### Claude Code
Config path: `~/.claude.json` or `.claude/mcp.json`

```json
{
  "mcpServers": {
    "boomtick": {
      "command": "npx",
      "args": ["-y", "@arii/boomtick-mcp"]
    }
  }
}
```

#### Cursor
Config path: `~/.cursor/mcp.json` or `.cursor/mcp.json`

```json
{
  "mcpServers": {
    "boomtick": {
      "command": "boomtick-mcp"
    }
  }
}
```

---

## 3. Core Standards & Invariants

- **Always prefer Tier 1 MCP tools when connected.**
- **`td` is the canonical CLI.** `td-cli` has been retired and will not be reintroduced. No backwards-compatibility shims, aliases, or symlinks are permitted. All agents and workflows must invoke `td`.
- **Never modify generated artifacts directly.** Trace source files and rebuild.
- **Run preflight checks (`python3 -m dev_tools.maintenance preflight`) before submitting PRs or finalizing changes.**
- **One-step onboarding:** Run `./setup-agent.sh` to install dependencies, build the MCP server, register host configurations via `python3 -m dev_tools.maintenance install-mcp --execute`, and pre-warm `.agent-context.json`.
- **S5 Container-Only Execution:** On the S5 home server, all CLI coding agents (`agy`, `muse`, `kiro-cli`, `pi`, `copilot`, etc.) and all repository coding, worktrees, builds, tests, `td`, MCP, and Agent Ledger CLI commands MUST run exclusively inside the Docker container `remote-terminal-1` (defined in `arii/remote-server` `docker-compose.yml` / `terminal/Dockerfile`) under `/srv/remote-server` and `/srv/repos/<name>`. Never code, create worktrees, or install dev toolchains/CLIs on the S5 host (`/home/ari`); SSH to S5 is transport only, and missing host tools are never a blocker. Explicit host exceptions: `momentum-ws` and `claude` remain untouched on the host; `sf-promises` is temporarily permitted on the host only until its Archil FUSE mount works inside `remote-terminal-1`.

---

## 4. Commands

- `pnpm test`: root Vitest suite, then the MCP and workflows package suites
- `pnpm run test:python` — Python (pytest) suite
- `python3 -m dev_tools.maintenance preflight`: doctor, type-check (MCP, workflows, root `tsc`), lint, overlap, merge simulation (no tests)
- `pnpm run lint` — eslint, oxlint, package lint, Python lint/format and fallow
- `pnpm run type-check` and `pnpm run type-check:ts` — TypeScript type checks

## Working rules (keep slop out)

- For an explicitly approved implementation issue, use the [issue-coder skill](.agents/skills/issue-coder/SKILL.md) for scoped worktree, verification and PR handoff.

- Search for an existing helper before writing one. Duplicates cost us later.
- Edit before you add. A new file needs a one-line reason in the PR.
- No new dependency without saying what it replaces or enables.
- No placeholder code that returns fake success. Fail loudly or don't ship it.
- Docs describe what exists. Verify every path, script and workflow you mention.
- Before reporting done, run `python3 -m dev_tools.maintenance preflight` and paste the result. Also run `python3 .agents/scripts/audit-ai-slop.py`, which CI runs and preflight does not. Run focused functional checks when behavior changes. Since #1533, the TypeScript integration checks block and the root Vitest suite reports without blocking. CI and release still run Python suites; they are not a blanket local requirement.

## 5. Code Map

| Repo | Holds | Visibility |
| --- | --- | --- |
| `arii/skills` | Ari's personal skills | Private |
| `arii/boomtick` | Shared tools and shared skills | Public |
| `arii/remote-server` | Only what runs or describes the S5 server and Buttons | Public |

- `mcp` — MCP server source
- `cli` — Python CLI source
- `tokens-with-taste` — standalone Python 3.11+ LLM gateway and token/cost audit package
- `workflows`: constrained LangGraph.js workflows behind the standalone workflow runner
- `lib`, `scripts` — TypeScript review/impact-analysis code and helper scripts
- `src` — `index.css`, read by the repo-context builder
- `tests` — root Vitest unit tests
- `docs` — project documentation

## 6. Conventions

- Use ESM `import`/`export` in TypeScript.
- Use `import` and `from ... import` in Python.
- Name TypeScript tests `*.test.ts` and Python tests `test_*.py`.
