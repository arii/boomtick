# Repository Onboarding, Workflows, and Integration Guide

Welcome to the `arii/boomtick` repository! This document serves as the single source of truth for onboarding developers and integrating `boomtick` using the **Zero-Submodule Strategy** into downstream consumer repositories.

---

## Dev container (canonical)

Open the repo in the dev container (.devcontainer/devcontainer.json: Node 24, Python 3.12, pnpm, gh, Docker-in-Docker). Post-create installs dependencies and runs pnpm agent:prime once; do not rerun prime unless the checkout/context is stale. AGENTS.md is the only always-read instruction file (CLAUDE.md and Copilot are pointers). Per-machine notes go in .agent-local.md at the repo root — untracked and gitignored, never commit it. Use MCP only where it is already installed in your harness.

## Onboarding Checklist

Use this checklist to ensure all prerequisites and configuration steps are complete when setting up Boomtick in a new repository:

- [ ] **Initialize Context Index**: Create `.agent-context.json` in your repository root to establish the workspace index.
- [ ] **Create Repository Configuration**: Add `project_config.json` at your repository root with `github_repo` and AI review model chain configurations.
- [ ] **Configure GitHub Secrets**: Set up required repository secrets:
  - `GEMINI_API_KEY`: Required for multi-modal code review and vision pipelines (Gemini API is the sole supported AI provider for code review).
  - `GITHUB_TOKEN` (or GitHub App Token `APP_ID` / `APP_PRIVATE_KEY`): For repository-scoped actions.
- [ ] **Install Integration Paradigm**: Select and set up PyPI package (`pip install boomtick-cli`), Docker container (`ghcr.io/arii/boomtick`), or npm MCP package (`@arii/boomtick-mcp`).
- [ ] **Integrate GitHub Composite Actions**: Reference Boomtick composite actions (such as `setup-workspace`, `chatops`, `ai-review`, and `impact-analysis`) in your `.github/workflows/`.
- [ ] **Verify Local Setup & Schemas**: Test CLI commands or MCP tools locally and run schema contract synchronization (`pnpm run verify:schemas` if developing locally).
- [ ] **Install Git Hooks**: Run `bash scripts/setup-hooks.sh` so the tracked `post-merge` (dependency refresh) and `pre-push` (fast schema/runtime gates) hooks are active. Re-run after a fresh clone — Git does not track `.git/hooks`. Bypass the push gate once with `SKIP_HOOKS=1 git push` if needed.
- [ ] **Generated Schemas (no action needed)**: `cli/dev_tools/cli-schema.json` and `cli-commands-schema.json` are gitignored. The git hooks regenerate them when missing, as do `td schema --generate`, `python3 -m dev_tools.maintenance warm-context`, and `pnpm verify:schemas`. Readers tolerate their absence, so a fresh clone works before the first generation.

---

## Problem Statement

To enable rapid deployment of autonomous agent tooling, low-latency AI-driven PR reviews, and automated verification suites across multiple projects, developers need a streamlined way to integrate `boomtick`.
Coupling downstream repositories via Git submodules introduces deep filesystem dependencies, complex tree synchronizations, and fragile CI builds. A decoupled, zero-submodule approach using standalone packages, Docker containers, and composite GitHub Actions is required.

## Goal

- Provide a step-by-step blueprint for incorporating `boomtick` into downstream repositories via package managers, Docker containers, and composite actions.
- Document setup procedures, local run commands, and workspace contract synchronization patterns.
- Outline workflow integration and secret configuration to maintain consistent operational automation.
- Define branching, PR, and collaboration rules to maintain repository hygiene.

## Non-Goals

- Detailing the business logic of specific parent applications.
- Documenting remote server hosting provisioning.

## Proposed Approach

This guide details the integration lifecycle of `boomtick` in four operational stages: **Zero-Submodule Integration Paradigms**, **GitHub Actions Integration**, **Local Run & MCP Workflows**, and **Collaboration & Branching Strategy**.

---

### Zero-Submodule Strategy

Downstream consumer repositories integrate Boomtick's powerful automation capabilities **without** initializing it as a git submodule. Boomtick is consumed as a standalone PyPI package, a Docker container image, an npm MCP package, or via GitHub composite actions. This decouples your workflows from direct filesystem dependency trees, speeding up CI pipelines and eliminating submodule overhead.

#### 1. PyPI Package (`boomtick-cli`)

The Python CLI developer tool (`td`) and automation utilities are available directly via PyPI under `boomtick-cli`.

```bash
# Standard pip installation
pip install boomtick-cli

# Fast installation with uv
uv pip install boomtick-cli
```

Verify installation:
```bash
td --help
```

#### 2. Docker Container (`ghcr.io/arii/boomtick`)

The published image is the Node.js review runner behind the BoomTick AI Code Review action (`action.yml`). It contains no Python and no `td` CLI; install those from option 1 instead. The supported way to use it is the GitHub Action. The same runner can be run locally against a checkout:

```bash
docker pull ghcr.io/arii/boomtick:latest

# Review PR 123 in the current checkout (the runner writes its report there)
docker run --rm -v $(pwd):/github/workspace \
  -e GITHUB_TOKEN=$GITHUB_TOKEN \
  -e GEMINI_API_KEY=$GEMINI_API_KEY \
  -e BOOMTICK_PR_NUMBER=123 \
  ghcr.io/arii/boomtick:latest
```

Git trust inside the container is limited to the mounted `/github/workspace`; there is no wildcard `safe.directory`. Commit-tagged images are also available for reproducible builds (e.g. `ghcr.io/arii/boomtick:sha-<commit_sha>`).

#### 3. MCP Server via npm (`@arii/boomtick-mcp`)

Before using the globally installed MCP in `remote-terminal-1` for a capped
review, check it against a build from the intended BoomTick checkout. On
`main`, update the checkout from `origin/main` first, then run:

```bash
pnpm --filter @arii/boomtick-mcp build
installed_mcp="$(dirname "$(readlink -f "$(command -v boomtick-mcp)")")"
diff -qr mcp/dist "$installed_mcp"
```

A nonzero diff means the global MCP is stale even if the package versions
match. Rebuild the terminal image from the intended BoomTick revision before
relying on its global executable. The CLI sends quote-only reviews through
`--quote-review`, never through the dispatch-capable `--review` entry point.

The Model Context Protocol (MCP) server enables AI agent environments (such as Claude Desktop or IDE extensions) to interact with Boomtick capabilities.

```bash
# Global installation using npm or pnpm
npm install -g @arii/boomtick-mcp
# or
pnpm add -g @arii/boomtick-mcp

# Execute directly via npx / pnpm dlx
npx @arii/boomtick-mcp
```

---

### 1. Repository Configuration & Setup

Every downstream repository consuming `boomtick` requires workspace configuration files at its root.

#### Step 1: Create `project_config.json`
Add `project_config.json` to declare base parameters for `td` and AI review model routing.

> **Note:** Only the Gemini API is supported for AI triage and code review at this time. Configurations must specify supported Gemini models (e.g., `gemini-2.5-flash`, `gemini-2.5-pro`, `gemini-1.5-flash`, `gemini-1.5-pro`). Third-party providers and models (such as OpenAI, DeepSeek, or LLaMA) are not supported.

```json
{
  "github_repo": "your-org/your-repo",
  "vite_base_path": "/",
  "triage_chain": {
    "primary": "gemini-2.5-flash",
    "fallbacks": ["gemini-1.5-flash"],
    "max_retries": 2
  },
  "code_review_chain": {
    "primary": "gemini-2.5-pro",
    "fallbacks": ["gemini-2.5-flash", "gemini-1.5-pro"],
    "max_retries": 3
  }
}
```

#### Step 2: Initialize `.agent-context.json`
Create `.agent-context.json` to index repository metadata and scope definitions for agent operations.

#### Step 3: Runtime Expectations
Any host repository running `boomtick` tools locally or in CI should align with:
- **Node.js**: `v24.x` (or `v20+`)
- **pnpm**: `v10.x`
- **Python**: `python 3.10+` (preferably with `uv` or standard venv)

---

### 2. GitHub Actions Integration

Instead of local script paths or submodules, reference Boomtick's composite actions directly in your repository's `.github/workflows/`:

#### Available Reusable Actions
Boomtick exposes the following Composite Actions under `arii/boomtick/.github/actions/` (or `mcp/actions/`):

1. **`setup-workspace`**: Installs Node, Python, and the `td` developer tool natively onto the runner.
   ```yaml
   uses: arii/boomtick/.github/actions/setup-workspace@main # nosemgrep: yaml.github-actions.security.github-actions-mutable-action-tag.github-actions-mutable-action-tag
   with:
     setup-node: 'true'
     setup-python: 'true'
   ```

2. **`chatops`**: Handles comment parsing and automatically dispatches appropriate workflow operations.
   ```yaml
   uses: arii/boomtick/.github/actions/chatops@main # nosemgrep: yaml.github-actions.security.github-actions-mutable-action-tag.github-actions-mutable-action-tag
   with:
     comment_body: ${{ github.event.comment.body }}
     author_association: ${{ github.event.comment.author_association }}
     issue_number: ${{ github.event.issue.number }}
     github_token: ${{ secrets.GITHUB_TOKEN }}
   ```

3. **`ci-repair`**: Coordinates automated CI failure tracking and self-repair fix sessions.
   ```yaml
   uses: arii/boomtick/.github/actions/ci-repair@main # nosemgrep: yaml.github-actions.security.github-actions-mutable-action-tag.github-actions-mutable-action-tag
   with:
     run_id: ${{ github.event.workflow_run.id }}
     run_url: ${{ github.event.workflow_run.html_url }}
     head_sha: ${{ github.event.workflow_run.head_sha }}
     head_branch: ${{ github.event.workflow_run.head_branch }}
     github_token: ${{ secrets.GITHUB_TOKEN }}
   ```

4. **AI review (drop-in for any repo)**: Add one step to a `pull_request` workflow; only the `GEMINI_API_KEY` secret is required. The PR number and `github.token` are picked up automatically, and the App inputs (`github-app-id`, `github-app-private-key`) are optional for posting as a bot identity.
   ```yaml
   on: pull_request
   permissions:
     contents: read
     pull-requests: write
   jobs:
     ai-review:
       runs-on: ubuntu-latest
       steps:
         - uses: actions/checkout@v7
           with:
             fetch-depth: 0 # the review diffs against the base branch
         - uses: arii/boomtick@<sha-or-tag>
           with:
             gemini-api-key: ${{ secrets.GEMINI_API_KEY }}
   ```
   Pin `<sha-or-tag>` to a release tag or commit, not `main`.

5. **`impact-analysis`**: Performs blast-radius checks and posts review summaries.
   ```yaml
   uses: arii/boomtick/.github/actions/impact-analysis@main # nosemgrep: yaml.github-actions.security.github-actions-mutable-action-tag.github-actions-mutable-action-tag
   with:
     github_token: ${{ secrets.GITHUB_TOKEN }}
     gemini_api_key: ${{ secrets.GEMINI_API_KEY }}
   ```

#### GitHub Secrets Configuration
Configure the following Secrets in your repository settings:
- `GEMINI_API_KEY`: Required credential enabling Gemini API multi-modal vision and code review pipelines (only Gemini API is supported for AI code review at this time).
- `GITHUB_TOKEN` or GitHub App Token (`APP_ID` & `APP_PRIVATE_KEY`): Passed as `github_token` input to composite actions.

---

### 3. Local Run & Verification Workflows

#### Schema & Contract Synchronization
To keep TypeScript MCP schemas and Python CLI models in sync during local development, run:
```bash
pnpm run verify:schemas
```
This triggers `scripts/verify-schemas.mjs`, which generates CLI schemas from Python models and updates TypeScript MCP contracts.

#### Running Tests Locally
- TypeScript / MCP unit tests:
  ```bash
  pnpm --filter @arii/boomtick-mcp run test
  ```
- Python CLI unit tests:
  ```bash
  pnpm run test:python
  # or
  PYTHONPATH=cli pytest cli/tests
  ```

#### Activating the MCP Server Locally

You can automatically detect installed agent hosts (Antigravity CLI, Claude Code, Cursor, VS Code) and register `boomtick-mcp` using `td`:

```bash
python3 -m dev_tools.maintenance install-mcp --execute
# or
python3 -m dev_tools.maintenance install-mcp --execute
```

Alternatively, manually configure your MCP client configuration (e.g. `~/.claude.json` or `.cursor/mcp.json`):
```json
{
  "mcpServers": {
    "boomtick": {
      "command": "npx",
      "args": ["-y", "@arii/boomtick-mcp"],
      "env": {
        "GITHUB_TOKEN": "your_github_token",
        "GITHUB_OWNER": "your_org",
        "GITHUB_REPO": "your-repo"
      }
    }
  }
}
```

---

### 4. Collaboration & Branching Strategy

To maintain a clean history and prevent breaking changes across repositories, adhere to standard collaboration rules:

- **No Direct Push to Main**: All changes must be delivered via Pull Requests from feature branches.
- **Squash & Rebase Merges**: Maintain a linear git history.
- **Conventional Commits**: Commit messages must adhere to [Conventional Commits](https://www.conventionalcommits.org/) (e.g., `feat:`, `fix:`, `docs:`, `chore:`) to ensure release automation functions properly.
- **Independent Package Updates**: Downstream repositories bump Boomtick PyPI/Docker/npm package tags independently, eliminating tightly-coupled git submodule pointer updates.

---

## Alternatives Considered

- **Maintaining Submodule Integration**: Keeping git submodules as a legacy integration mode. *Rejected* because submodules create deep filesystem dependencies, fragile CI checkouts, and pointer sync friction across downstream repositories.
- **Separate Quickstart File**: Creating a `docs/onboarding.md` document. *Rejected* because centralizing documentation in `docs/onboarding.md` avoids duplication and documentation fragmentation.

## Architectural Impact

- **Zero-Submodule Integration**: Repositories consume Boomtick as standard PyPI packages, Docker containers, npm packages, or GitHub composite actions.
- **Zero-Drift Contracts**: Unified Python-to-TypeScript contract validation without filesystem coupling.
- **Low-Overhead Maintenance**: Downstream consumer repositories stay clean and focused on their own application logic.

## Scope

This onboarding and integration guide applies to all downstream consumer repositories, developers, and autonomous systems integrating `boomtick`.

## DEFINITION OF DONE

1. `docs/onboarding.md` is updated to remove submodule instructions.
2. `docs/onboarding.md` includes instructions for PyPI (`pip install boomtick-cli`), Docker (`ghcr.io/arii/boomtick`), and MCP package usage (`@arii/boomtick-mcp`).
3. A clear "Onboarding Checklist" is present in the guide.
4. The issue successfully validates against `python3 -m dev_tools.maintenance validate-github-issue`.
