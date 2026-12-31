# TokensWithTaste

A local OpenAI-compatible chat gateway that chooses a model for each task by
balancing completion efficacy against cost from the live catalog, with SQLite
traces and actionable token audits. No LiteLLM runtime dependency, Router, or
proxy: its pinned price map is **data only**.
Python 3.11+.

## Quick start

```sh
cd tokens-with-taste
python3.11 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[test]'
# Export only keys you actually have. .env.example is NOT loaded automatically.
export GROQ_API_KEY='your-key'
twt sync
twt models --free --tools
twt serve
# Another terminal:
curl -i http://127.0.0.1:8000/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -H 'X-Privacy: strict' -H 'X-Session-Id: my-task' \
  -d '{"model":"default","messages":[{"role":"user","content":"Hello"}]}'
```

Gateway: **127.0.0.1:8000/v1**, including `GET /v1/models` and
`POST /v1/chat/completions`. `serve --port` changes the port, not the bind address.
`model: default` and `route:default` select task-aware catalog routing; an exact
catalog ID or `provider/id` restricts selection to that model. `stream` is always forced
to `false`. This is a single-process local tool, not a public authenticated proxy.

### Run without API keys (Ollama)

Install [Ollama](https://ollama.com/download) (verified with 0.17.7). Start it
on `127.0.0.1:11434` with `OLLAMA_NO_CLOUD=1`. If Ollama runs as a background
service, [configure that service and restart it](https://docs.ollama.com/faq#how-do-i-disable-ollamas-cloud-features)
instead of starting a second server.

```sh
ollama pull qwen2.5:0.5b
export TWT_OLLAMA_MODEL=qwen2.5:0.5b
twt sync
twt serve
# From another terminal, send the same curl request as above.
```

Use the same `TWT_OLLAMA_MODEL` for both sync and serve. This selects only the
named local model, even if hosted credentials are set. Sync requires the model
to support chat; the gateway verifies cloud is disabled before sending prompts
and never falls back to a hosted provider in this mode. Tools are offered only
if Ollama advertises them; structured output is not enabled in local mode.
Context audits use the running model's context limit when available and the
model's advertised maximum otherwise.
Reported API cost is zero when usage is known; this excludes local compute.
Unset `TWT_OLLAMA_MODEL` to restore hosted catalog routing.

### Audit commands

```sh
twt sync                           # live REST discovery + metadata, no fake responses
twt models --free --tools          # chat, free-eligible, tool-capable intersection
twt audit --flagged                # JSON lines, trace IDs and flags
twt inspect TRACE_ID               # Markdown prompt/tokens/attempts/response diagnostic
twt report                         # JSON spend/calls/tokens/flags per route/provider/model
twt report --since 2026-11-16       # UTC date or ISO timestamp (inclusive)
twt --db /path/to/private.db report # --db is a global option
twt credits --config credits.json  # configured balances, expiry and known receipt spend
python -m pytest -v
```

`credits.json` is optional. It is keyed by provider name, for example
`{"openrouter": {"balance_usd": 10, "expires_on": "2027-02-01"}}`.
Use UTC calendar dates; omit either field if unknown. The report flags expired
credits and those expiring within 14 days, including today. Balances are
operator-provided, not queried or adjusted by receipt spend. Use the same
`--since` as `twt report` to compare spend for a particular window.

To make a balance count for routing, record it as a verified credit offer:
`twt credits --config credits.json --record [--source NAME]` stamps the
balances with the source and verification time (an entry may also carry a
`models` list limiting it to those model ids; `expires_on` is taken as the end
of that UTC day). While an offer is fresh (verified within 24 hours) and
unexpired, strong and Factory selection rank a covered attempt first, the
quote endpoint reports its effective cost as 0, dispatch holds the attempt
bound against the remaining balance so concurrent traces cannot spend it
twice, and the response carries `X-Credit-Offer: <provider>` with the actual
cost settled afterwards. Stale, expired, out-of-scope or under-funded attempts
get no credit, and caller cost ceilings and the daily budget still use the
nominal bound, so credit never widens a hard limit.

`GET /v1/credits` reads the recorded offers without dispatching upstream
requests. It uses the same loopback-origin boundary as `/v1/observability` and
returns a `credits` list with one entry per offer: `provider`, `source`,
`remaining`, `unit`, `expires_at`, and `verified_at`. Amounts stay in their
native units and are never converted or combined across providers. `expires_at`
is JSON `null` when expiry is unknown; it is never inferred. Empty stores,
expired offers and stale offers remain distinguishable from the response and
its timestamps, and an empty store returns an empty list. Non-USD offers and
offers with unknown expiry are visible here but are not eligible for
USD-denominated routing. The
response contains no credentials, API keys or tokens and is sent with
`Cache-Control: no-store`.

Default database: `~/.local/share/twt/catalog.sqlite3`; override with `TWT_DB`
or `--db`. It contains **full prompts and responses**, including tool arguments.
New directories are private and the database is chmod 0600. Protect backups,
and do not share `inspect` output without checking its contents. HTTP
authorization headers and credential values are never saved. There is no
automatic trace deletion or redaction.

## Routing, limits and costs

Hosted candidates can come from **Google, Groq, NVIDIA, Mistral, OpenRouter,
SambaNova, Cloudflare, and Nebius**. This list is not a priority or route order.
For each task, TwT filters the live catalog for eligible models and chooses by
balancing expected completion efficacy against cost; it does not follow a fixed
provider or model sequence. Availability, capabilities, context and output
limits, privacy, budgets, cooldowns, and current account eligibility all affect
the candidates, so selection is reevaluated for every request. Google, Groq,
NVIDIA, OpenRouter, SambaNova, and Cloudflare require verified free eligibility
for default-route candidates. Mistral is metered and requires API billing
access; free Studio/playground access does not provide API access. Nebius is
also paid. Unknown free-tier eligibility is not assumed. An explicit model
request may select a paid model and restricts selection to that model. Errors
and traces identify candidates excluded by these constraints and why.

Some providers are off by default (`default_disabled` in `providers.json`) and
are invisible to sync, routing and model listings until named in
`TWT_ENABLED_PROVIDERS` (comma-separated; unknown IDs fail closed). Runware is
spec only, not yet live: its OpenAI-compatible endpoint
`https://api.runware.ai/v1` and three documented AIR model IDs are recorded
from [Runware's compatibility docs](https://runware.ai/docs/platform/openai).
Its model listing is not verified, so sync uses that static list without
contacting Runware. No Runware prices are recorded, so its models are paid with
unknown prices: a cost ceiling or daily budget skips them. Prices, output
limits, tool support and data retention need verification before enabling.

Enable `openai,amd-tokenlab` with `OPENAI_API_KEY` and `AMD_API_KEY`, then sync.
Both providers discover models from their live account listings. OpenAI models
without positive input and output prices in the pinned LiteLLM price source
are excluded from routing. Priced models remain subject to the request ceiling
and daily cap below. AMD Token Lab supplies its own model capabilities from
`https://api.tokenlab.amd.com/v1/models` and is not eligible for strict privacy.
Select models from either provider by their published `/v1/models` IDs;
discovering a model does not add it to a curated route.
[AMD's developer program](https://developer.amd.com/ai-developer-program/)
offers Token Lab API access as a free benefit. Its
[developer community write-up](https://devcommunity.amd.com/t/1385) documents
the separate points budget: API calls have zero cash cost, but
consumes a finite provider-enforced points allocation. TwT USD receipts do
not measure those points. Account access and credit expiry are managed in the
[Token Lab dashboard](https://notebooks.amd.com/tokenlab); leave the provider
disabled without active credits. No paid AMD models are eligible.

For accounts without access to a provider, set `TWT_DISABLED_PROVIDERS` to a
comma-separated list of provider IDs, for example `TWT_DISABLED_PROVIDERS=mistral`.
Exclusions override credentials, cached catalog rows, per-provider model pins and
explicit model requests. Disabled providers are not contacted for catalog sync
or inference and are hidden from model listings; cached rows are retained for
history, not deleted. Unknown IDs fail closed to catch misspellings. Apply the
setting to the gateway process (including service adapters that pass an explicit
provider configuration), not only to the calling client. This does not change
paid budgets or turn another provider into free capacity. A source change alone
does not update an installed/running service.
This excludes only provider API traffic. It does not block Mistral websites,
remove separate browser-based access, or establish that a web adapter/login works.

`X-Privacy: strict` permits **only Groq and Cloudflare** in hosted mode, excludes training
providers, and otherwise follows the same filters. Unknown policy values are JSON `null`.
Groq may retain reliability/abuse logs unless account ZDR is enabled.

Before calling, the gateway checks credentials (recording missing env names),
privacy, synced chat modality, requested model, tools, JSON/JSON-schema
capability, budget, cooldown, then RPM. Unknown chat/tool/JSON support fails
closed. OpenRouter `:free` or zero price alone is **not** chat/tool evidence:
`architecture.output_modalities` and `supported_parameters` are checked.
Other providers use exact-ID OpenRouter cross-references or exact LiteLLM
provider/model entries for capabilities; no fuzzy name matching. Non-OpenRouter
prices come only from that provider's LiteLLM entry, never another provider's
OpenRouter marketplace price. Missing capabilities remain
unknown/unsupported. `response_format.type=json_schema` needs schema support.
Google uses a free-tier account: its catalog prices are zero, and old Google
receipt estimates are excluded from today's paid budget without rewriting traces.

HTTP 5xx and 429 pause the model for the reported `Retry-After` (seconds or an
HTTP date), or for 30 seconds (5xx) or 60 seconds (429) when unspecified.
Transport failures pause both free and paid models for 300 seconds.
Paid cost of a failed attempt without usage remains unknown, not zero.

Upstream HTTP 400 and 422 end the request.
Credential and funding rejections (401, 402 or an explicit 403 key limit) and
daily-quota 429s pause the provider across requests. TwT saves the rejection
and skips that provider until Retry-After, the reported reset, or 24 hours if no
reset was reported. Listing models does not establish that inference works and
does not clear the pause.
The trace reason records it, e.g.
`upstream HTTP 429; cooldown 60s`. A request never resends to a model it already tried. Exhausted-route errors include `rate_limited_only`.
`TWT_FREE_WAIT_SECONDS` sets the per-request wait budget (0–60 seconds, default
60). A local 60-second sliding-window
counter includes every actual attempt, not skips. Configured RPM: Groq's two
listed GPT OSS models 30, OpenRouter **`:free` only** 20, listed SambaNova
models 20, Cloudflare non-paid text default 300 (one static model verified for tools).
**No local cap is configured for undocumented limits**. Daily values are
catalog metadata, not locally enforced; actual provider/account quotas remain
authoritative. RPM counters reset on restart; cooldown deadlines persist. Models
and providers become eligible again when their deadlines pass. Run one server/worker.
A short lock protects the budget/cooldown check and RPM slot reservation;
upstream HTTP calls run concurrently outside that lock.

Optional `TWT_DAILY_BUDGET_USD` is a finite nonnegative number. Before each paid
dispatch, TwT atomically reserves its worst-case cost against that UTC day's
settled spend and open reservations. A paid attempt that does not fit or
cannot be bounded is not sent. Strong and coding routes return HTTP 402 when
no candidate fits the daily budget; other routes skip blocked candidates.
Free models remain eligible. Settlement replaces the reservation with actual
cost or retains the bound if usage is unknown. Open reservations survive
restarts and count against their admission day. Usage outside this gateway
is not visible.
OpenAI has a separate hard **$4.00** ceiling per America/Los_Angeles day.
Before each gateway-routed OpenAI attempt, TwT reserves its worst-case cost
against that ceiling, including unsettled attempts. Settlement replaces the
reservation with the reported cost or retains the upper bound if cost is
unknown. Reservations persist across restarts until the attempt is settled
or its admission day ends. `GET /v1/spend/openai` reports the cap, committed
cost, reserved subtotal, and the trace split when blocked. The direct
OpenAI pilot does not pass through this gateway or use this budget.
Optional request header `X-Max-Cost-Usd` (finite, nonnegative; otherwise 400)
is a per-request ceiling. Before each paid attempt the gateway adds that
attempt's worst case (the `cost_upper_bound_usd` estimate below: one prompt
token per request byte plus overhead, and the full output limit) to the actual
or reserved cost of every earlier attempt in the request. If the sum exceeds
the ceiling, or a cost cannot be bounded (unknown price, no output limit), the
attempt is skipped without dispatch and its reason starts with
`request cost ceiling`. Zero-priced free models always pass. The bound is a
heuristic estimate, not certified provider billing: it assumes the provider
bills at catalog prices and honors `max_tokens`. `/v1/models`
lists `request_cost_ceiling` in `features` so clients can check support first.

Requests with `X-Session-Id` share a persistent **$1.00** cap per session.
Set `TWT_SESSION_CAP_USD` to change the cap. Before dispatch, TwT atomically
reserves the estimated worst-case cost against settled and reserved session
spend, in addition to any request ceiling and the independent OpenAI daily cap.
Unsettled reservations survive a restart; settlement uses reported cost or
retains the upper bound if cost is unknown. Once the cap is exhausted, even
free requests for that session return HTTP 402 (`session_cap_reached`).
Clients must reuse the same session ID across calls and resumes; the cap
does not cover requests without that ID or usage outside the gateway.

Session cap, request ceiling and provider eligibility rejections have an
`X-Trace-Id` even when no upstream request was sent. Look it up with
`POST /v1/receipts` and `{"trace_ids": ["<trace UUID>"]}`. Receipts include
`session_id`, `http_status` and the number of dispatched `upstream_attempts`;
zero-dispatch rejections include their `error_type` and `reason`.

`GET /v1/observability?since=<timestamp>&until=<timestamp>&limit=20`
reads the same ledger without dispatching requests. Send timezone-aware ISO
timestamps; the window includes `since` and excludes `until`. The response
has newest-first `receipts` and `rejections` lists (up to `limit` each),
window-wide `spend_by_provider` (settled attempt costs and separate unsettled
attempt counts), and `routes` with the latest recorded status, model, trace,
and timestamp for each curated alias, independent of the window. A route
without traffic is `null`; this is recorded history, not an active probe.
Run `TWT_OBSERVABILITY_CANARY_SOCKET=<socket> python -m pytest -s
tests/test_live_observability.py` against an isolated gateway.

Use `route:coding`, `route:strong`, or `route:fast` for the corresponding
curated tier. `route:default` and `default` use the strong tier. After a catalog
sync, aliases use models with tool support, known prices, and sufficient
context. The fast tier admits midsize models or reasoning models with
published speed-oriented names; strong requires reasoning or large published
parameter counts; coding requires more context and a coding or flagship
reasoning variant. Lightweight variants are excluded. Each tier admits only
its curated providers; models outside the rules remain available by exact
ID. TwT ranks by price only within a tier, with curated provider order
breaking price ties. An upstream failure on the explicit strong or coding
alias ends that request; the next request reevaluates cooldowns.

Use the `/v1/models` ID to select an exact provider and model. A leading TwT
provider name reserves that namespace even when the provider or model is
unavailable; TwT never falls back to another provider for that ID. If an
upstream model ID itself starts with a TwT provider name, include its actual
provider prefix (for example, `openrouter/<upstream-model-id>` for OpenRouter).

To verify hosted routing and provider health, run
`python -m pytest -s tests/test_live_curated_routes.py` from this directory.
Set `TWT_CANARY_SOCKET` to the production gateway's private Unix socket, or
`TWT_CANARY_PORT` to a separate synced loopback gateway. Verify that the
gateway session cap is $1 before running. This opt-in check uses one fresh
session and a $0.01 ceiling per request. It writes a private `receipt.json` for
each of the four aliases and verifies a structured tool call from a catalog
model and exactly one upstream dispatch. The test prints each model, trace,
settled cost, and receipt file path. A failed probe
fails its test without skipping the other probes; inspect its receipt file for
billing and upstream failure details.

For budget rejection verification, use a separate Nebius-only canary with a
fresh DB and the session cap set to the worst-case budget for one
`nebius/zai-org/GLM-5.3-Flash` test request (see the body in the test).
Run `TWT_BUDGET_CANARY_PORT=<port> python -m pytest tests/test_live_rejection_receipts.py`.
It makes one paid call and checks that subsequent budget/provider rejections
reconcile with receipts. To exercise the already-exhausted precheck, restart
only the canary with the same DB and a cap equal to the seed receipt's
`cost_usd`, then run the exhausted test with
`TWT_BUDGET_CANARY_EXHAUSTED_SESSION` set to the seed receipt's `session_id`.

Response headers: `X-Trace-Id`, `X-Provider-Used`, `X-Cost-Usd`,
`X-Audit-Flags` (comma-separated; empty when clean). Cost is a token-price
estimate, **not an invoice**: prompt tokens × input price + completion tokens
× output price. Cache discounts, separate reasoning rates, media/request fees,
taxes and subscription charges are not modeled. Unknown prices return
`X-Cost-Usd: unknown` and SQLite `cost_usd: null`, never fabricated zero.
`known_cost_usd` always retains the sum of known attempt costs, including failed
attempts; `cost_complete` is false if any called attempt is unpriced or lacks
usage. Budget checks count that known sum even when the total is incomplete.
Free costs assume the documented free/evaluation tier; verify your account tier before
using a paid key. Account eligibility and remaining free quotas cannot be
inferred from a model list. Reports show unknown-cost call counts separately.
NVIDIA models are marked free-eligible and their prices are zeroed because
NVIDIA documents free hosted prototyping access, not because the catalog proves
this account has that entitlement. Account entitlement remains unverified.

## Trace schema and audits

SQLite `models` stores a provider/ID registry; `traces` stores each trace's JSON
with ID, UTC timestamp, requested route, privacy, session ID, final/last-called
provider and model, status, latency, tokens (prompt/completion/reasoning/visible),
cost, flags, full request and response. Each attempt is also stored separately
in `attempts(trace_id, ordinal, data)`: provider/model, timestamp, called/skip,
reason, HTTP status, latency, full sent payload/received payload, tokens and
cost. When Google receives tool calls made by other providers (no
`thought_signature`), those assistant turns and their tool results are sent as
plain text and the attempt records `tool_history_conversion` (turn and result
counts, reason). Signed Google turns stay structured. Skips are retained too. `tool_calls` stores canonical signatures scoped
by session. Authorization is never part of recorded payloads.

| Flag | Exact trigger | Report recommendation |
|---|---|---|
| EXCESSIVE_REASONING | reasoning > 3 × visible tokens; visible = max(0, completion − reasoning) | lower reasoning effort or cap max_tokens |
| TOOL_CALL_LOOP | repeated function name + canonical JSON arguments in the same explicit `X-Session-Id` | deduplicate tool calls |
| CONTEXT_BLOAT | prompt > 32,000 tokens or > 80% of known context window | trim/summarize history |
| FALLBACK_CASCADE | more than one actual upstream call (skips alone do not count) | repair/deprioritize the provider with most failures, with reasons |
| TRUNCATED_MAX_TOKENS | any choice has `finish_reason: length` | raise max_tokens or shorten the task |

Session IDs must be stable for one task and different for unrelated tasks.
Without a session ID, tool signatures are not compared across requests.
Providers that omit usage cannot yield a reliable usage/cost audit; missing
counts are null, never invented token estimates. Reports separately count
unknown-usage calls. Trace-level token fields describe the final successful
completion; attempts retain usage from unsuccessful providers too.
Report totals aggregate spend and tokens per actual attempt's provider/model,
including failed attempts. Group calls count upstream attempts, not skips;
group flag counts count affected traces once per provider/model, while overall
flag counts count traces once. Traces with only skips contribute no spend rows.

## Catalog sources

`twt sync` in hosted mode fetches [OpenRouter's public catalog](https://openrouter.ai/api/v1/models)
and the [pinned LiteLLM map](https://raw.githubusercontent.com/BerriAI/litellm/d034fb681ca296a0f082a224043eda62a2ce82d4/model_prices_and_context_window.json).
Pin: **d034fb681ca296a0f082a224043eda62a2ce82d4**. It then polls credentialed
provider `/models` endpoints; NVIDIA and SambaNova lists also work publicly.
OpenRouter needs no key for discovery, but **does** need one for inference.
Missing keys skip authenticated discovery with explicit env names. Per-provider
listing errors preserve that provider's cache; a successful empty listing
clears it. Global source fetch errors fail sync without replacing the catalog.
`twt serve` and `twt_service.py` run the same sync at startup and every 12
hours, and retry hourly after a failure, so `twt sync` by hand is only for an
immediate refresh or for `twt` commands with no gateway running.
Catalog rows are selectable only while their sync stamp is fresh (24 hours);
a retained cache ages out and then surfaces as an empty catalog rather than
serving stale model IDs and prices. Provider endpoint paths that are not
verified are blocked instead of guessed: their checked-in model lists are
stored for visibility with `listed: false` provenance and are never
selectable, and sync says so instead of reporting them as synced.

Map fields used: `mode`, `max_input_tokens`, `input_cost_per_token`,
`output_cost_per_token`, `supports_function_calling`, `supports_response_schema`.
OpenRouter fields used: `id`, `pricing.prompt`, `pricing.completion`,
`context_length`, `architecture.output_modalities`, `supported_parameters`
(`tools`, `response_format`, `structured_outputs`). The map's
`supports_tool_choice`, parallel-tool and specialized-price fields exist but
are not used to claim unsupported guarantees. LiteLLM data is third-party
metadata, not live authenticated capability or pricing verification.

## Provider verification table

**All checked 2026-11-16.** Sources below are public provider documentation
unless labeled otherwise. Prices are USD per million tokens, input/output,
unless stated otherwise. `providers.json` carries checked/source provenance;
env names are this project's configuration convention, not remotely discovered
values. No provider credentials were available. A public model-list success
does not prove unauthenticated inference or account-specific availability.

| Provider / base URL / env | Verified models, prices and limits | Privacy / source / unauthenticated probe |
|---|---|---|
| Google: `https://generativelanguage.googleapis.com/v1beta/openai`; `GOOGLE_API_KEY` | `gemini-3.5-flash-lite`: free input/output; paid $0.30/$2.50 text. Numeric limits unset. [Pricing](https://aistudio.google.com/docs/pricing), [limits](https://ai.google.dev/gemini-api/docs/rate-limits) | Free data “Used to improve our products: Yes”; non-strict. [Compatibility](https://ai.google.dev/gemini-api/docs/openai). Compatible `/models` **404**, native `/v1beta/models` **403**. |
| Groq: `https://api.groq.com/openai/v1`; `GROQ_API_KEY` | `openai/gpt-oss-20b`, `openai/gpt-oss-120b`: free table **30 RPM / 1000 RPD** each. Listed paid prices $0.075/$0.30 and $0.15/$0.60. [Limits](https://console.groq.com/docs/rate-limits), [models](https://console.groq.com/docs/models) | Strict eligible; [agreement §4.2](https://console.groq.com/docs/legal/services-agreement) prohibits training without permission. [Retention caveats](https://console.groq.com/docs/your-data). [Compatibility](https://console.groq.com/docs/openai). `/models` **403**, `error code: 1010` (not a clean auth test). |
| NVIDIA: `https://integrate.api.nvidia.com/v1`; `NVIDIA_API_KEY` | Live catalog IDs only; no pinned model IDs. Developer Program free prototyping per [product docs](https://docs.api.nvidia.com/nim/docs/product). Numeric limits unset: [FAQ](https://forums.developer.nvidia.com/t/nvidia-nim-faq/300317) says they vary. | Non-strict; [trial terms §3.3](https://assets.ngc.nvidia.com/products/api-catalog/legal/NVIDIA%20API%20Trial%20Terms%20of%20Service.pdf): content may improve products including AI models. [OpenAI example](https://docs.api.nvidia.com/nim/reference/deepseek-ai-deepseek-v4-flash-infer). `/models` **200**, observed 39 models. |
| Mistral: `https://api.mistral.ai/v1`; `MISTRAL_API_KEY` | Free-model eligibility, prices and numeric limits unset. `mistral-small-latest` is a [quickstart example](https://docs.mistral.ai/getting-started/quickstarts/studio/activate-and-generate-api-key.md), not proof of free eligibility. [Limits](https://docs.mistral.ai/admin/billing-usage/usage-limits.md) are account/model-specific. | Non-strict; [Free-mode training policy](https://help.mistral.ai/en/articles/347617-do-you-use-my-user-data-to-train-your-artificial-in) allows training with opt-out; [ZDR](https://docs.mistral.ai/admin/monitor-comply/zero-data-retention.md) paid only. `/models` **401** `{"detail":"Invalid API Key"}`. |
| OpenRouter: `https://openrouter.ai/api/v1`; `OPENROUTER_API_KEY` | [Public catalog](https://openrouter.ai/api/v1/models): observed 468 entries; 14 `:free`, 17 zero prompt/completion price. Not all are chat. [Free limits](https://openrouter.ai/docs/api-reference/limits): **20 RPM**, 50 RPD below $10 all-time purchased credits, 1000 RPD at/above $10. Daily cap unset because tier unknown. | Non-strict, upstream-dependent [privacy](https://openrouter.ai/docs/guides/privacy/data-collection). [OpenAI quickstart](https://openrouter.ai/docs/quickstart). `/models` **200**, no key. |
| SambaNova: `https://api.sambanova.ai/v1`; `SAMBANOVA_API_KEY` | [Free limits table](https://docs.sambanova.ai/docs/en/models/rate-limits): `DeepSeek-V3.1`, `DeepSeek-V3.2`, `Meta-Llama-3.3-70B-Instruct`, `gpt-oss-120b`, `gemma-4-31B-it`: **20 RPM / 20 RPD**. Prices unset except documented free tier. DeepSeek IDs absent from observed live list; only discovered IDs become routable. | Non-strict: [no-training claim](https://community.sambanova.ai/t/data-handling-and-retention/1314) is a community/support response, not contractual. [Plans](https://cloud.sambanova.ai/plans) says purchase credits to run first requests, conflicting with free limits table; verify entitlement. [Base URL](https://docs.sambanova.ai/docs/en/get-started/api-keys-urls.md). `/models` **200**, 5 models. |
| Cloudflare: `https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1`; `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID` | Model IDs/prices unset. [Pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/): 10,000 free Neurons/day, then $0.011/1000 Neurons on Workers Paid. [Limits](https://developers.cloudflare.com/workers-ai/platform/limits/): non-paid text default **300 RPM**; paid model limits differ. | Strict eligible per [no training / retention policy](https://developers.cloudflare.com/workers-ai/platform/data-usage/). [Compatible URL format](https://developers.cloudflare.com/workers-ai/configuration/open-ai-compatibility/). Placeholder-account `/ai/v1/models` **405**, not an account-auth check. Model discovery blocked, not guessed. Static `@cf/ibm-granite/granite-4.0-h-micro` is tools-capable per its [model page](https://developers.cloudflare.com/workers-ai/models/granite-4.0-h-micro/) (Function calling: Yes, checked 2026-11-24). |
| Nebius: `https://api.tokenfactory.nebius.com/v1`; `NEBIUS_API_KEY` | No fixed models, prices or limits. Live IDs and map prices are synced when a key is supplied. [Dynamic limits](https://docs.tokenfactory.nebius.com/ai-models-inference/rate-limits.md); no local RPM cap. | Non-strict until policy/account ZDR verified. [Legal guide](https://docs.tokenfactory.nebius.com/legal/legal-quick-guide) and [terms](https://docs.tokenfactory.nebius.com/legal/terms-of-service) differ on speculative-model training/applicability. Canonical [migration guide](https://docs.tokenfactory.nebius.com/other-capabilities/migration-guide), [compatibility](https://docs.tokenfactory.nebius.com/switch.md). Both hosts **401**, below. |

### Nebius migration evidence

[Migration guide](https://docs.tokenfactory.nebius.com/other-capabilities/migration-guide):
“We are announcing **Nebius Token Factory**, the next evolution of Nebius AI Studio”;
“Update your API end points to: **https://api.tokenfactory.nebius.com/v1**”.
The guide's old-key deadline is January 31, 2026 (already past); we do not assume
old keys work. Canonical documentation, not a responding old host, determines
the configured URL.

Unauthenticated observations on 2026-11-16:

```text
GET https://api.studio.nebius.com/v1/models -> 401
{"detail":"Couldn't authenticate. Reason: token is not present"}
GET https://api.tokenfactory.nebius.com/v1/models -> 401
{"detail":"Couldn't authenticate. Reason: token is not present"}
```

## Verification status / blocked

* **All providers:** authenticated inference, actual account model entitlement,
  billing tier/prices, remaining daily quota and settings are blocked: needs
  API key. Test MockTransport responses are confined to `tests/`; they do not
  establish real provider success.
* **Google:** compatible model-list path returned 404; native listing needs a
  key. Account-specific numeric RPM/RPD unset; free model eligibility is
  documented only for the recorded example, not every discovered model.
* **Groq:** 403 security response does not establish auth behavior; free limits
  and paid prices are public docs, not verified account billing. ZDR must be
  checked/enabled by the account owner.
* **NVIDIA:** fixed RPM/daily limits unset; hosted free-prototyping entitlement
  and privacy settings unverified. Trial policy excludes strict routing.
* **Mistral:** free-eligible models, prices and numeric limits unset. Models
  without verified free eligibility are not default-route candidates.
* **OpenRouter:** current purchase tier (50 vs 1000 RPD) and individual upstream
  privacy policies unknown. Zero price never establishes capabilities/privacy.
* **SambaNova:** formal current privacy guarantee and effective free entitlement
  unresolved; free documentation conflicts with plans page. Paid prices unset.
* **Cloudflare:** no real account probe; model IDs, model-specific prices and
  compatible model-discovery path/schema unverified. Discovery and therefore
  routing remain blocked even with keys until verified; no model is invented.
* **Nebius:** authenticated models/prices/limits and applicable privacy contract
  blocked; no fixed ID/price/quota is configured.
* A synchronized third-party price/capability entry is not authenticated proof.
  Unknowns stay null/unsupported. Missing keys and unsupported candidates are
  traceable errors, never simulated successful completions.

## CI

The Tokens with Taste job in `.github/workflows/ci.yml` installs this explicit
package and runs pytest on Python 3.11. Tests use `httpx.MockTransport` and ASGI
transport, with no external network or credentials.
