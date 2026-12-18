# Instruction Layers

AGENTS.md is the only always-read instruction file; CLAUDE.md and .github/copilot-instructions.md are pointers to it. This document is on demand.

| File | Use For | Never Use For |
| -------------------------------- | ------------------------------- | ----------------------- |
| `.agents/AGENT_CONTRACT.md` | Invariant rules (always wins) | Specify CLI flags |
| `cli/dev_tools/cli-schema.json` | Canonical CLI authority | Define UI style rules |
| `AGENTS.md` | Primary MCP protocol, tool hierarchy, runtime rules | Duplicate CLI schema |
| `.agents/workflows/` | Task-specific protocols, incl. audit/review rules | Redefine core rules |

## Resolution Order

When two layers conflict, the higher row wins. `AGENT_CONTRACT.md` always
takes precedence. `cli-schema.json` always wins over any example in `AGENTS.md`
or a workflow file.

## Key Relationships

- `.agent-context.json` embeds `cli_schema` and `file_tree` — a single read
  covers both `cli-schema.json` and repository structure. Use
  `read_repo_context` (Tier 1 MCP) to get it.
- `AGENTS.md` defines the MCP → `td` → bash escalation path
  for every task category. Consult it before any GitHub or repo operation.
  and enforced by `./setup-agent.sh`.
