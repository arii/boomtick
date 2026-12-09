# boomtick-workflows

Fixed LangGraph workflows exposed by the MCP `run_workflow` tool. The
`boomtick://workflows/registry` resource lists their inputs.

| Workflow | behavior |
|---|---|
| `echo` | Echoes the message without inference. |
| `structured_extract` | Makes one cost-capped TwT `route:coding` completion (a single upstream choice), validates the forced tool output, and returns a summary and up to five tags. |

For MCP, pass `{"workflow":"structured_extract","text":"…","sessionId":"my-session","maxCostUsd":0.01}`.
The CLI uses the same workflow via the installed `boomtick-mcp` executable:

```sh
printf '%s\n' 'TwT routes capped model calls and retains auditable receipts.' |
  td ai extract --session-id "extract-$(uuidgen)" --max-cost-usd 0.01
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
td ai review 123 --repo owner/repo --session-id "review-$(uuidgen)" --max-cost-usd 0.01
```

The CLI asks a TwT gateway advertising `coding_cost_quote` whether the patch
fits the per-request ceiling before sending any completion. It splits an
oversized patch by file, or by changed lines if a single file cannot fit.
Chunks share the same session and each has the supplied request ceiling.
Every observation must cite a changed line from its own chunk. A successful
review includes combined observations and a `receipts` array (trace, provider,
model, settled cost, and files per chunk). A failed chunk fails the review
and reports receipts collected before the failure. `--no-cache` bypasses
cached GitHub inputs; the TwT review is never cached.

Run the opt-in live MCP/CLI integration test on S5 with
`BOOMTICK_LIVE_TWT=1 pnpm --filter @arii/boomtick-mcp test src/mcp/twt.live.test.ts`
after building/installing the candidate MCP and making the candidate CLI
available on PATH. It uses a dedicated session and a $0.01 ceiling for each call.
Set `BOOMTICK_LIVE_REVIEW_REPO` and `BOOMTICK_LIVE_REVIEW_PR` to a repository
and PR to include the live review test. Set `BOOMTICK_LIVE_REVIEW_CHUNKS=1`
to require multiple chunks and `BOOMTICK_LIVE_REVIEW_CEILING` to set the
approved per-request ceiling for that test.
