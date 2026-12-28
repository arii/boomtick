---
name: ai-slop-cleanup
description: Remove AI-generated cruft from a codebase and get it to a clean, working, verifiable state. Use when the user mentions "AI slop", dead code, duplicate helpers, bloated or over-engineered code, unused dependencies, fake or aspirational docs, agent-generated mess, or wants a repo to actually build, run, and pass tests. Also use when setting up guardrails (AGENTS.md/CLAUDE.md, CI) to stop coding agents from re-introducing slop.
---

# AI Slop Cleanup

Agent-written code accumulates predictable waste: files nobody calls, three versions of the same helper, dependencies never imported, wrappers with one caller, and docs describing features that don't exist. Remove it in order of payoff, always against a passing check, so cleanup is safe and each step is easy to review.

## Prerequisite
Confirm an archive branch or tag exists so deletion is recoverable. Establish a baseline: does it build, and what does the smoke test say? Record failures that exist *before* you touch anything.

## Removal order (highest payoff first)

1. **Dead files and directories.** Find files nothing imports or references. Check `git log --stat -- <path>`: files untouched since the initial generation commit are prime suspects. Tools: `knip` (JS/TS), `vulture` (Python), `ts-prune`.
2. **Unused dependencies.** `depcheck` or `knip` (JS), `pip-extra-reqs`/`deptry` (Python). Remove, reinstall clean, rerun build and tests.
3. **Duplicate implementations.** Search for same-purpose functions under different names (`jscpd`, or grep for similar signatures). Pick the best one, redirect callers, delete the rest.
4. **Fake or aspirational docs.** For each claim in README/docs, verify it or delete it. Replace with: what it does, how to run it, how to test it, known broken.
5. **Over-abstraction.** Inline wrappers, managers, factories, and config layers with a single caller or single value. Fewer layers makes later fixes cheaper.
6. **Dead branches inside files:** commented-out blocks, unreachable code, TODO stubs that return placeholders. Placeholder implementations that silently "succeed" are especially harmful; make them fail loudly or remove them.
7. **Style and lint, last.** It is cosmetic and drowns real changes in diff noise.

## Rules while cleaning
- One category of removal per commit, with the check run before committing. This keeps a bad deletion trivially revertable.
- If removal breaks the smoke test, revert that commit rather than patching forward.
- Don't delete anything you can't explain. If unsure, move it to the archive branch and note it.
- Never keep `legacy/`, `old/`, `deprecated/`, `archive/` or `*_old` copies in the working tree. Git history and the archive branch already preserve them, and in-tree copies get read, searched, and loaded as if they were live. Delete them, and note the commit or tag that holds the last version.
- Fix real bugs separately from cleanup so behavior changes are visible.

## Ratchet: keep slop from returning
- **CI** that runs build, typecheck, tests, and the smoke test on every PR. A red repo accepts no new features. GitHub Actions minutes on private repos cost money, so ask before adding a workflow there; otherwise use a documented local check command or a pre-commit hook.
- **Agent rules file** (`AGENTS.md` / `CLAUDE.md`). Keep it short and explain the why. Include: prefer editing existing code over adding files; don't add dependencies without justification; reuse existing helpers (search first); never leave stubs that pretend to work; run the smoke test before saying done; keep PRs small enough to read.
- **Status honesty:** a `STATUS.md` or README table listing each component as working / experimental / broken.

Template for the rules file:
```markdown
# Working rules
- Search for an existing helper before writing one; duplicates cost us later.
- Edit before you add. New files need a one-line reason in the PR.
- No new dependency without saying what it replaces or enables.
- No placeholder code that returns fake success. Fail loudly or don't ship.
- Delete retired code instead of moving it to a `legacy/` or `old/` folder; git history keeps it.
- Run `<smoke test command>` before reporting done, and paste the result.
```

## Output
Report: what was removed (grouped by category with line/file counts), what was verified working, what remains broken, and what guardrails were added. Be explicit about anything you could not verify.
