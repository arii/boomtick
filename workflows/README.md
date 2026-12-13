# boomtick-workflows

Fixed LangGraph workflows exposed by the MCP `run_workflow` tool. The
`boomtick://workflows/registry` resource lists their inputs.

| Workflow | behavior |
|---|---|
| `echo` | Echoes the message without inference. |
| `structured_extract` | Makes one cost-capped TwT `route:coding` completion (a single upstream choice), validates the forced tool output, and returns a summary and up to five tags. |
| `verify_and_review` | Uses current `td check-issue` receipts, optional `td diff-ux`, and the same capped exact-patch review used by `python3 -m dev_tools.maintenance review-pr`. |
| `issue_brief` | Uses the pinned issue snapshot and selects context with `td search-context`, resolves snippets from the exact commit, and extracts a scoped checklist. |
| `triage_to_issue` | Extracts a draft, checks GitHub for duplicate titles or evidence markers, and returns a payload without filing anything. |

Internal factory workflows take an argument object. All three require `head` (full commit SHA), `sessionId`, and `maxCostUsd`.
Use `BOOMTICK_REPO_PATH` to configure the checkout. To select a linked
worktree of that repository, pass its absolute `worktree` path. Git HEAD
must be clean; receipt generation checks it before and after the workflow.

For `verify_and_review`, pass `specFile` relative to the worktree; the
spec must be committed at that head. If supplied, `ux` takes `baseUrl`,
`headUrl` and `routes`. Serve the two builds on loopback with an
`X-BoomTick-Revision` response header identifying their commits.
Run `td issue-brief --session-id <fresh-id> --max-cost-usd <ceiling>` from a
managed worktree. It and `td review-issue` reserve and settle against the same
$5 issue ledger. Provision the local index with
`python3 -m dev_tools.maintenance index-context`.
Triage creates a draft before an issue exists and uses its own capped session.
TwT factory receipts record task success from schema validation and, for
review, grounding against the changed lines. Routing filters by live catalog
capabilities and ranks by quoted cost per smoothed success within the free,
Google, and Nebius tiers.
For `triage_to_issue`, pass `repo` and sanitized evidence as `text`.
Duplicate checks are exact normalized title or evidence marker checks
against GitHub's search index, not semantic matching.

The CLI uses the same workflow via the installed `boomtick-mcp` executable:

```sh
printf '%s\n' 'TwT routes capped model calls and retains auditable receipts.' |
  python3 -m dev_tools.maintenance extract-structured --session-id "extract-$(uuidgen)" --max-cost-usd 0.01
```

Set `TWT_UDS` to the production socket when available (on S5,
`/run/twt/gateway.sock`); otherwise the HTTP endpoint must be loopback.
`TWT_BASE_URL` defaults to `http://127.0.0.1:8000/v1` and can be set to
`http://twt/v1` with a Unix socket. The gateway must advertise
`request_cost_ceiling`. The request uses `X-Max-Cost-Usd` and `X-Session-Id`;
reuse the session ID when several calls should share the gateway's session cap.

On success, `result.receipt` contains `traceId`, `provider`, `model` and
`costUsd`. Missing budget or session input, an unreachable gateway, cap
rejection, and invalid structured output are errors. There is no provider
bypass, retry, or schema repair in the workflow.

To review a real GitHub PR without posting or approving it:

```sh
python3 -m dev_tools.maintenance review-pr 123 --repo owner/repo --session-id "review-$(uuidgen)" --max-cost-usd 0.01
```

The CLI fetches the full GitHub patch. Before quoting with a TwT gateway advertising
`coding_cost_quote`, the planner represents deleted files, common lockfiles,
snapshots, and known generated paths with one file-level entry each. It quotes against a $0.05 per-request ceiling
and splits oversized requests by file or by changed lines within a file.
It checks the sum of all chunk quotes against `--max-cost-usd` before dispatch,
then caps each request at its own quote. All chunks share a session.
Use `--quote-only` to run the same budget check and report planned chunks
without dispatching any completion. Every observation must cite a changed line
or file-level entry from its own chunk; file-level entries are verification notes,
not line-level findings. Ungrounded findings are discarded and reported as
`droppedFindings` in the review and each chunk receipt, even if none remain.
A grounded error yields `Not Approved`; warning-only reviews yield `Review Required`; and
reviews with no grounded finding above info yield `Approved`. The workflow now caches identical
Diff+file review inputs in `/tmp/boomtick-review-cache.json` by default so reruns stay stable and
reuse the same review artifact. A successful review includes combined observations,
`quotedTotalUsd`, and each chunk's files, trace, provider, model, quote and settled cost. A failed
chunk fails the review and reports receipts collected before the failure. `--no-cache` bypasses
cached GitHub inputs; the TwT review cache remains in place for identical diffs.

Run the opt-in live MCP/CLI integration test on S5 with
`BOOMTICK_LIVE_TWT=1 pnpm --filter @arii/boomtick-mcp test src/mcp/twt.live.test.ts`
after building/installing the candidate MCP and making the candidate CLI
available on PATH. It uses a dedicated session and a $0.01 ceiling for each call.
Set `BOOMTICK_LIVE_REVIEW_REPO` and `BOOMTICK_LIVE_REVIEW_PR` to a repository
and PR to include the live review test. Set `BOOMTICK_LIVE_REVIEW_CHUNKS=1`
to require multiple chunks, `BOOMTICK_LIVE_REVIEW_MIN_PATCH_CHARS` to require
a large patch, and `BOOMTICK_LIVE_REVIEW_CEILING` to set the approved total
quoted review budget.
