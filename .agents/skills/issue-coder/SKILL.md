---
name: issue-coder
description: Implement one expressly approved issue in a scoped worktree and submit exact-head verification and receipts for human review.
---

1. Require an approved issue, spec revision, repository, base, and runner. Read the issue with `read_issue` or `td read-issue`.
2. Open or resume the issue worktree with `start_issue` or `td start-issue`. Use `issue_status` to compare the original checkpoint with the live branch, head, and dirty state. The checkpoint is shared by linked worktrees of the same clone. Record checklists and receipts separately.
3. Run `validate_spec` on the approved spec. Stop on missing or conflicting scope. Work only in the managed worktree and only in the allowed paths.
4. Run the approved Verify commands in the worktree, then `check_issue` or `td check-issue` with the issue number and approved spec if it is not at `docs/specs/issue-<N>.md`. These gates run preflight, audit, and scope; they do not replace Verify or complete CI.
5. With separate spend approval, use `review_issue` with the committed spec, session ID, and cap. Use `diff_ux` where visual verification is required.
6. Submit only with explicit push approval. Use `submit_issue` with title and base; record the head, Verify results, review receipt, and PR. Use `read_pr` and native GitHub CI tools for follow-up. Merge approval is separate.
