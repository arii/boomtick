---
name: boomtick
description: Instructions and schema reference for calling BoomTick MCP tools (RAG, repo, GitHub, gates) without validation errors.
---

# BoomTick tools

Use MCP `tools/list` or `td schema` for the current contracts. The available
agent tools are `read_repo_context`, `read_issue`, `read_pr`,
`search_context`, `validate_spec`, `start_issue`, `issue_status`,
`check_issue`, `diff_ux`, `review_issue`, and `submit_issue`.
The same CLI names use hyphens.

Read the issue and confirm approved scope before opening its worktree. Run
the issue's Verify commands in that worktree, then the issue checks. Use a
capped review only with spend approval. Submit only with explicit push
approval. GitHub writes outside submission and CI investigation use native
GitHub tools. Merge authority is separate.
