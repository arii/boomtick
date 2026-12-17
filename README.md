# Boomtick

Boomtick is developer tooling for GitHub work, combining a Python CLI, an MCP server, workflow helpers, Gemini review entrypoints and verification pipelines for projects such as `arii/tech-dancer`.

## Quick Start

From a fresh clone, run the setup script in the repository root. It sets up Node.js 24, pnpm 10.28.2, Python dependencies, and browser tooling; it also configures Git hooks and saves shell settings. Its validation step attempts MCP host registration and context-index warming.

```bash
./setup-agent.sh
```

`./setup-agent.sh` is the supported first-run path. It ends with a readiness summary for the td CLI, the MCP server and the TwT CLI, and exits nonzero when a required one is not usable, naming the fix for each failure. MCP host registration and context warming are optional and reported separately; their failure does not fail setup. The older `./install.sh` only installs the CLI and builds the MCP server (`--no-mcp` skips the build explicitly); without a package manager it now fails instead of warning and continuing.

Load the saved environment and check the CLI:

```bash
source "$HOME/.config/boomtick/env.sh"
python3 -m dev_tools.maintenance doctor
```

For MCP registration and direct stdio use, see [onboarding](docs/onboarding.md).

The repository keeps human design decisions separate from automated implementation and checks. A generated report is evidence to inspect, not permission to merge or deploy.

---

## Repository Architecture

The codebase has three main areas:

* **`mcp/` (Model Context Protocol Server):** Provides structured access to GitHub pull requests, repository state, CI logs and validation tools, including conflict resolution and branch creation.
* **`cli/` (`td`):** A terminal-based fallback and local automation toolkit. Integrates directly with the GitHub CLI (`gh`) to handle manual PR audits, conflict detection, and runtime consistency checks.
* **[`tokens-with-taste/`](tokens-with-taste/README.md):** Standalone Python 3.11+ LLM gateway, provider catalog, and token/cost audits (`twt`).

### Zero-Submodule Integration

Boomtick uses a direct standalone package, container, and composite action integration strategy. See [docs/onboarding.md](docs/onboarding.md) for how to integrate Boomtick into downstream repositories via PyPI (`boomtick-cli`), Docker (`ghcr.io/arii/boomtick`), npm (`@arii/boomtick-mcp`), or composite actions.

---

## Advanced AI Integration

* **Gemini API:** The code and visual review entrypoints support Gemini. A usable API key and available project capacity are required. Inspect the actual review output and logs: the current main implementation can return incomplete or empty results without a failed job. Do not treat that as approval. The corrective native-context/fail-closed work is on a separate branch, not part of main.
* **Review orchestration:** TypeScript clients call the Gemini REST API directly and combine specialist review results.
* **Context retrieval:** The Python CLI includes dependency-graph and vector-store tools. The review context command returns direct dependencies and dependents; it does not run vector search.

### Code review Action

In a `pull_request` workflow, grant the job `contents: read` for checkout
and `pull-requests: write` for the review comment. The job must have access to
the Gemini secret and a writable built-in GitHub token; fork PR workflows
normally do not have either.

```yaml
steps:
  - uses: actions/checkout@v7
    with:
      fetch-depth: 0
  - uses: arii/boomtick@<ref>
    with:
      gemini-api-key: ${{ secrets.GEMINI_API_KEY }}
      fail-on-verdict: 'true'
```

Replace `<ref>` with a pinned commit. The Action defaults to `github.token`.
A missing key or a runner exception fails the step regardless of
`fail-on-verdict`. A completed review with a FAIL verdict fails the step
only when that option is enabled.

Documentation source check: November 21, 2026. Local documentation links and setup-shell syntax were checked against this repository. A fresh-machine installation, host registration and live API review were not executed as part of that check.

---

## Documentation Index

* [Reusable Agent Skills](.agents/README.md#installable-skills) — Install the GitHub Actions health check or BoomTick review setup in your agent.
* [Developer Onboarding & Workflows](docs/onboarding.md) — Onboarding guide, codebase context, and collaboration workflows.
* [Agent Contracts and Standards](.agents/AGENT_CONTRACT.md) — Invariant rules for autonomous agent behavior.
* [Agent Workflows & MCP Protocol](.agents/README.md) — Tooling hierarchies (MCP → `td` → Bash) and enforcement rules.
* [CLI Developer Tooling](cli/README.md) — Guide to `td`, the Tier 2 local developer fallback.
* [MCP Server Configuration](mcp/README.md) — Setup, capabilities, and tools for the Boomtick MCP.
* [Release Process](docs/release-process.md) — Guidelines for deployment and release pipelines.
* [Impact Analysis Integration](docs/impact-analysis-integration.md) — Running and integrating blast-radius checks.
* [AI Review Policy](docs/ai-review-policy.md) — What fails the AI review check, the review cap, and how red verdicts are resolved.
* [MCP Testing](mcp/docs/testing.md) — Step-by-step verification protocols.

---

## Showcase / Live Projects

* **boomtick.blog**: [https://boomtick.blog](https://boomtick.blog) (Dance tech platform, event scheduling & digital business systems)
* **arii.github.io**: [https://arii.github.io](https://arii.github.io) (Personal portfolio & developer projects)

---

## Author

Created by **[Ariel Anders](https://arii.github.io)**, creator of **[Boomtick Blog](https://boomtick.blog)**.

<hr>

*Tags: #DevAI #EngineeringOperations #GeminiAPI #RAG #VectorStore #AgenticExecution #MCP #TypeScript #Python #Vite*
