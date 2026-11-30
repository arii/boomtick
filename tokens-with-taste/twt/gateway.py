import asyncio
import json
import os
import re
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from ipaddress import ip_address
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .audit import flags_for, usage
from .catalog import (
    OLLAMA_URL,
    base_url,
    catalog_models,
    configured_providers,
    disabled_providers,
    headers,
    missing,
    ollama_running_context,
    require_local_ollama,
)
from .catalog import (
    providers as hosted_providers,
)
from .costs import cost_upper_bound
from .store import Store, now


def loopback_origin(origin):
    try:
        parsed = urlsplit(origin)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.path
            or parsed.query
            or parsed.fragment
        ):
            return False
        if parsed.port == 0:
            return False
        return parsed.hostname == "localhost" or ip_address(parsed.hostname).is_loopback
    except ValueError:
        return False


def retry_seconds(value):
    try:
        seconds = float(value)
        return max(0, seconds) if seconds < float("inf") else 60
    except (TypeError, ValueError):
        try:
            return max(
                0, (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
            )
        except (TypeError, ValueError, OverflowError):
            return 60


OVERLOAD_STATUSES = (503, 529)
# 5xx statuses that signal provider unavailability. A 500 or 501 can come from one bad request, so it sets no cooldown.
OVERLOAD_COOLDOWN_STATUSES = (502, 503, 504, 529)
OVERLOAD_COOLDOWN_DEFAULT_SECONDS = 30
# Single-map TTL ceiling: no cooldown may park a model longer than
# this. A 52,154s OpenRouter free-tier reset once stalled dispatches
# for hours; re-probing every few minutes re-cools when quota is
# genuinely exhausted.
COOLDOWN_TTL_MAX_SECONDS = 300
OVERLOAD_COOLDOWN_MAX_SECONDS = 300
MODEL_UNAVAILABLE_STATUSES = (404, 410)
MODEL_UNAVAILABLE_COOLDOWN_SECONDS = 300
# A refused catalog candidate is one model, not a whole provider:
# HTTP 403 joins 404/410 as a model-specific refusal.
MODEL_REFUSAL_STATUSES = (403,) + MODEL_UNAVAILABLE_STATUSES
# The cascade may try the next eligible catalog model from the
# same provider, bounded so one request cannot walk a whole
# catalog (hundreds of rows) when the provider refuses every model.
STRONG_CANDIDATE_ATTEMPTS_PER_PROVIDER = 5
QUEUE_ROUTE_FEATURE = "queue_routing_phases"
ROUTED_MODELS = ("default", "route:default", "route:strong")
_PARAM_SIZE = re.compile(
    r"(?<![a-z0-9])(?:(\d+(?:\.\d+)?)b|(\d{2,3})m)(?![a-z0-9])", re.IGNORECASE
)
_SMALL_TIER = re.compile(
    r"(?<![a-z0-9])(?:micro|tiny|mini|small|nano)(?![a-z0-9])", re.IGNORECASE
)
_NON_CODING_VARIANT = re.compile(
    r"(?<![a-z0-9])(?:lite|tts|image|live)(?![a-z0-9])", re.IGNORECASE
)
_GEMINI_VERSION = re.compile(r"(?:^|/)gemini-(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:-|$)")
GOOGLE_SIGNATURE_CACHE_SIZE = 1024
# Blended USD per token used only to order paid models: input-heavy agent traffic.
BLENDED_INPUT_WEIGHT = 0.8
BLENDED_OUTPUT_WEIGHT = 0.2


def blended_price(model):
    if model["input_price"] is None or model["output_price"] is None:
        return float("inf")
    return (
        BLENDED_INPUT_WEIGHT * model["input_price"]
        + BLENDED_OUTPUT_WEIGHT * model["output_price"]
    )


def model_rank(model):
    # Price only, no static free tier: the catalog normalizes free
    # models to 0.0 prices, so they lead on merit. Unknown prices sort
    # last instead of jumping the queue on a free flag.
    version = _GEMINI_VERSION.search(model["id"])
    return (
        blended_price(model),
        model["input_price"] if model["input_price"] is not None else float("inf"),
        tuple(-int(part or 0) for part in version.groups()) if version else (0, 0, 0),
        model["id"],
    )


def overload_cooldown(response):
    """Bounded cooldown seconds after an overload status: Retry-After when sent, else a short default, capped."""
    if response.headers.get("Retry-After") is None:
        return OVERLOAD_COOLDOWN_DEFAULT_SECONDS
    return min(
        OVERLOAD_COOLDOWN_MAX_SECONDS, retry_seconds(response.headers["Retry-After"])
    )


def order_providers(providers, catalog, body, privacy, queue_phase=None):
    """Cheapest eligible model first by blended price, unknown price last.
    Free models carry 0.0 prices so they lead on merit, not by static
    tier. Price ties keep configured provider order. Providers skipped
    without a call (disabled, missing credentials, strict privacy, no
    eligible model) keep their configured position."""

    def callable_provider(provider):
        return (
            bool(eligible_models(catalog, provider, body, queue_phase))
            and provider["id"] not in disabled_providers()
            and not missing(provider)
            and not (
                privacy == "strict"
                and (
                    not provider["strict"]
                    or provider["trains_on_free_tier"] is not False
                )
            )
        )

    def rank(provider):
        best = model_rank(
            min(eligible_models(catalog, provider, body, queue_phase), key=model_rank)
        )
        # (price, input): ties keep configured provider order via the
        # stable sort below. Unknown prices are inf, so they sort last.
        return (best[0], best[1])

    ranked = iter(sorted([p for p in providers if callable_provider(p)], key=rank))
    return [next(ranked) if callable_provider(p) else p for p in providers]


def trace_headers(trace):
    return {
        "X-Trace-Id": trace["trace_id"],
        "X-Provider-Used": trace["provider"] or "none",
        "X-Cost-Usd": str(trace["cost_usd"])
        if trace["cost_usd"] is not None
        else "unknown",
        "X-Audit-Flags": ",".join(trace["flags"]),
        "X-Billing-Status": trace.get("billing_status", "unknown"),
    }


def _reset_delay(value):
    """Seconds until an epoch-milliseconds reset time, or None if the value is missing or malformed."""
    try:
        return int(value) / 1000 - time.time()
    except (ValueError, TypeError, OverflowError):
        return None


MAX_RESET_HEADER_SECONDS = 86400


def upstream_cooldown(response, payload, openrouter=False):
    delay = retry_seconds(response.headers.get("Retry-After"))
    if openrouter:
        # OpenRouter's own free-model 429 reports its quota reset in headers only.
        reset = _reset_delay(response.headers.get("X-RateLimit-Reset"))
        if reset is not None and reset > 0:
            delay = max(delay, min(reset, MAX_RESET_HEADER_SECONDS))
    error = payload.get("error")
    metadata = error.get("metadata") if isinstance(error, dict) else None
    if (
        isinstance(metadata, dict)
        and metadata.get("limit_source") == "openrouter_free_tier_daily"
    ):
        fields = metadata.get("headers")
        if isinstance(fields, dict):
            reset = _reset_delay(fields.get("X-RateLimit-Reset"))
            if reset is not None:
                delay = max(delay, reset)
    return min(delay, COOLDOWN_TTL_MAX_SECONDS)


TPM_LIMIT = re.compile(
    r"tokens per minute \(TPM\): Limit (\d+)(?:, Used (\d+), Requested (\d+))?"
)
TRY_AGAIN = re.compile(r"try again in (?:(\d+)m)?(?:(\d+(?:\.\d+)?)(ms|s))?")


KEY_LIMIT_COOLDOWN_SECONDS = 300


def refused_before_usage(payload):
    # Return a short reason when an upstream 403 refused the request before
    # any billable usage, else None.
    error = payload.get("error") if isinstance(payload, dict) else None
    if not isinstance(error, dict):
        return None
    metadata = error.get("metadata")
    if (
        isinstance(metadata, dict)
        and metadata.get("limit_source") == "openrouter_key_limit"
    ):
        return "upstream key limit: paid attempt refused at $0 cap"
    message = error.get("message")
    if isinstance(message, str) and "do not have access to model" in message:
        return "upstream access denied: key has no access to model"
    return None


def tpm_details(payload):
    """(limit, used, requested, wait seconds) from a Groq TPM error body; None when absent."""
    error = payload.get("error")
    message = error.get("message") if isinstance(error, dict) else None
    match = TPM_LIMIT.search(message) if isinstance(message, str) else None
    if not match:
        return None
    limit, used, requested = (int(g) if g else None for g in match.groups())
    wait = 0.0
    again = TRY_AGAIN.search(message)
    if again:
        minutes, amount, unit = again.groups()
        wait = int(minutes or 0) * 60 + float(amount or 0) / (
            1000 if unit == "ms" else 1
        )
    return limit, used, requested, wait


def error_response(message, status):
    return JSONResponse({"error": {"message": message}}, status_code=status)


def estimate_request_tokens(body):
    """Rough upper-ish token count of what a provider bills against its TPM limit.

    Uses ~4 characters per token over the serialized prompt fields plus the
    requested output cap, which Groq counts toward the request size.
    """
    prompt = {k: body[k] for k in ("messages", "tools", "response_format") if k in body}
    chars = len(json.dumps(prompt, default=str, ensure_ascii=False))
    output = max(
        (
            v
            for v in (body.get("max_tokens"), body.get("max_completion_tokens"))
            if type(v) is int
        ),
        default=0,
    )
    return -(-chars // 4) + output


def nebius_length_retry(request, model, prompt_tokens):
    limits = {
        key: request[key]
        for key in ("max_tokens", "max_completion_tokens")
        if key in request
    }
    context = model.get("context_length")
    output_cap = model.get("max_output_tokens")
    if not limits or any(
        type(n) is not int or n <= 0 for n in (*limits.values(), context, output_cap)
    ):
        return None
    old = max(limits.values())
    prompt = max(prompt_tokens or 0, estimate_request_tokens(request) - old)
    new = min(2 * old, output_cap, context - prompt)
    return {key: new for key in limits} if new > old else None


def coding_model(model, body, *, queue=False):
    model_id = model["id"].lower()
    if (
        model_id in {"auto", "free"}
        or model_id.endswith(("/auto", "/free"))
        or _NON_CODING_VARIANT.search(model_id)
    ):
        return False
    sizes = [
        float(b) if b else float(m) / 1000 for b, m in _PARAM_SIZE.findall(model_id)
    ]
    if (sizes and max(sizes) < 14) or (queue and _SMALL_TIER.search(model_id)):
        return False
    output = model.get("max_output_tokens")
    requested = [
        n
        for key in ("max_completion_tokens", "max_tokens")
        if type(n := body.get(key)) is int
    ]
    return (model.get("context_length") or 0) >= 32768 and (
        output is None or output >= max([8192, *requested])
    )


def eligible_models(catalog, provider, body, queue_phase=None):
    candidates = [m for m in catalog if m["provider"] == provider["id"] and m["chat"]]
    requested = body.get("model", "default")
    strong_route = requested == "route:strong"
    default_route = requested in ("default", "route:default") or strong_route
    if strong_route:
        # route:strong candidates are every catalog model this
        # provider serves that is eligible for this request,
        # in catalog rank order. No hand-set model name is
        # consulted: the synced catalog row is the source of
        # truth for the model id and for what it can serve.
        # The local Ollama model is the one exception: Ollama
        # has no catalog row, so a configured local model
        # keeps its name.
        if provider["id"] == "ollama":
            requested = provider.get("local_model") or "default"
        else:
            requested = "default"
    elif default_route:
        requested = body.get("provider_models", {}).get(provider["id"], requested)
    if requested not in ("default", "route:default"):
        candidates = [
            m
            for m in candidates
            if requested in (m["id"], f"{provider['id']}/{m['id']}")
        ]
    # Strong is a paid tier: free catalog models are excluded so a
    # weak free fallback (granite-micro, flash-lite) can't burn a
    # coder budget without completing the work (#1495). The
    # explicitly configured local model is exempt: Ollama has no
    # catalog row, costs nothing to run, and is only ever present
    # through operator configuration.
    if queue_phase == "free":
        candidates = [
            # Some catalog entries have explicit $0 pricing but free=false.
            {**m, "free": True}
            for m in candidates
            if provider["id"] != "nebius"
            and m.get("input_price") == m.get("output_price") == 0
            and (
                not body.get("tools")
                or provider["id"] == "ollama"
                or coding_model(m, body, queue=True)
            )
        ]
    elif queue_phase == "nebius":
        candidates = [
            m
            for m in candidates
            if provider["id"] == "nebius"
            and not m["free"]
            and m["tools"]
            and m.get("input_price") is not None
            and m.get("output_price") is not None
            and (m["input_price"] > 0 or m["output_price"] > 0)
            and coding_model(m, body, queue=True)
        ]
    elif queue_phase == "google":
        candidates = [
            m
            for m in candidates
            if provider["id"] == "google"
            and not m["free"]
            and m["tools"]
            and m.get("input_price") is not None
            and m.get("output_price") is not None
            and (m["input_price"] > 0 or m["output_price"] > 0)
            and coding_model(m, body, queue=True)
        ]
    elif strong_route and provider["id"] != "ollama":
        # Strong is the paid tier: exclude $0-priced models even when they
        # are not flagged free. They sort first on price, 200 with unusable
        # output, and starve paid models that could complete the work.
        # (Unknown prices are refused at reserve under a ceiling anyway.)
        candidates = [
            m
            for m in candidates
            if not m.get("free")
            and ((m.get("input_price") or 0) > 0 or (m.get("output_price") or 0) > 0)
            and m["tools"]
            and coding_model(m, body)
        ]
    elif default_route and not strong_route and provider.get("free_only"):
        candidates = [m for m in candidates if m["free"]]
    if body.get("tools"):
        candidates = [m for m in candidates if m["tools"]]
    if body.get("response_format") and body["response_format"].get("type") != "text":
        capability = (
            "json_schema"
            if body["response_format"].get("type") == "json_schema"
            else "json"
        )
        candidates = [m for m in candidates if m.get(capability)]
    return candidates


def is_error_list(payload, status):
    return (
        status >= 400
        and isinstance(payload, list)
        and bool(payload)
        and all(isinstance(row, dict) and "error" in row for row in payload)
    )


def payment_required(payload):
    error = payload.get("error")
    if not isinstance(error, dict):
        return False
    return any(
        isinstance(value := error.get(field), str)
        and value.upper() in {"PAYMENT_REQUIRED", "PAYMENT_METHOD_REQUIRED"}
        for field in ("code", "type")
    )


_UNPARSEABLE = object()


def _decode_json(text):
    try:
        return json.loads(text)
    except ValueError:
        return _UNPARSEABLE


def unoffered_tool_names(body, payload):
    """Tool names in reply tool_calls that the request did not offer in `tools`.

    Only requests that offer tools are checked; without a tool list there is
    nothing to validate against.
    """
    if not body.get("tools"):
        return []
    offered = {
        tool["function"].get("name")
        for tool in body.get("tools") or []
        if isinstance(tool, dict) and isinstance(tool.get("function"), dict)
    }
    names = []
    for choice in payload.get("choices") or []:
        message = choice.get("message") if isinstance(choice, dict) else None
        calls = message.get("tool_calls") if isinstance(message, dict) else None
        for call in calls if isinstance(calls, list) else []:
            function = call.get("function") if isinstance(call, dict) else None
            name = function.get("name") if isinstance(function, dict) else None
            if name not in offered:
                names.append(name)
    return names


def normalize_tool_arguments(payload):
    """Rewrite each tool_calls[].function.arguments as a single-encoded JSON
    string: some providers (Cloudflare Granite) double-encode it — a JSON
    string whose decoded content is another JSON string — which downstream
    clients reject as invalid tool args."""
    for choice in payload.get("choices") or []:
        message = choice.get("message") if isinstance(choice, dict) else None
        if not isinstance(message, dict):
            continue
        for call in message.get("tool_calls") or []:
            function = call.get("function") if isinstance(call, dict) else None
            if not isinstance(function, dict):
                continue
            arguments = function.get("arguments")
            if not isinstance(arguments, str):
                if arguments is not None:
                    function["arguments"] = json.dumps(arguments, default=str)
                continue
            inner = _decode_json(arguments)
            if isinstance(inner, str):
                inner = _decode_json(inner)
            if inner is _UNPARSEABLE:
                continue
            function["arguments"] = (
                inner if isinstance(inner, str) else json.dumps(inner, default=str)
            )


def bound_tool_calls(payload, max_fanout=20):
    """Bound multi-tool fan-out and deduplicate identical tool calls."""
    for choice in payload.get("choices") or []:
        message = choice.get("message") if isinstance(choice, dict) else None
        if not isinstance(message, dict):
            continue
        calls = message.get("tool_calls")
        if not isinstance(calls, list):
            continue
        seen = set()
        deduped = []
        for call in calls:
            if not isinstance(call, dict):
                continue
            func = (
                call.get("function") if isinstance(call.get("function"), dict) else {}
            )
            call_id = call.get("id")
            name = func.get("name") or call.get("name")
            args = func.get("arguments") or call.get("arguments")
            key = (call_id, name, str(args))
            if key in seen:
                continue
            seen.add(key)
            deduped.append(call)
            if len(deduped) >= max_fanout:
                break
        message["tool_calls"] = deduped


def cloudflare_messages(messages):
    """Workers AI accepts only string message content: join text parts, null becomes "".

    Returns (messages, dropped): dropped counts non-text parts (images, audio) that
    have no string form and are left out, so the attempt can record it."""
    if not isinstance(messages, list):
        return messages, 0
    flat = []
    dropped = 0
    for message in messages:
        content = message.get("content") if isinstance(message, dict) else ""
        if isinstance(message, dict) and not isinstance(content, str):
            if content is None:
                content = ""
            elif isinstance(content, list):
                texts = [
                    part["text"]
                    for part in content
                    if isinstance(part, dict)
                    and part.get("type") == "text"
                    and isinstance(part.get("text"), str)
                ]
                dropped += len(content) - len(texts)
                content = "\n".join(texts)
            else:
                content = json.dumps(content, default=str)
            message = {**message, "content": content}
        flat.append(message)
    return flat, dropped


THOUGHT_BLOCK_RE = re.compile(
    r"<thought>.*?</thought>|<thinking>.*?</thinking>", re.IGNORECASE | re.DOTALL
)


def strip_leaked_thoughts(content):
    """Drop model-emitted thought blocks echoed in assistant history.

    Gemma-style models emit literal <thought>...</thought> text alongside
    function calls; when that turn is replayed as history the leaked block
    confuses the next turn and burns context on every retry (22k-token
    trace that ended MALFORMED_RESPONSE). Only exact thought/thinking
    blocks are removed; all other content passes through untouched.
    Never raises.
    """
    try:
        if not isinstance(content, str):
            return content
        lowered = content.lower()
        if "<thought>" not in lowered and "<thinking>" not in lowered:
            return content
        return THOUGHT_BLOCK_RE.sub("", content)
    except (re.error, TypeError, AttributeError):
        return content


def google_tool_signature(call):
    extra = call.get("extra_content")
    google = extra.get("google") if isinstance(extra, dict) else None
    signature = google.get("thought_signature") if isinstance(google, dict) else None
    return signature if isinstance(signature, str) and signature.strip() else None


def google_signature_error(payload):
    raw = payload.get("raw_payload")
    for row in raw if isinstance(raw, list) else [payload]:
        if not isinstance(row, dict):
            continue
        error = row.get("error")
        message = error.get("message") if isinstance(error, dict) else error
        if any(
            isinstance(value, str) and "thought_signature" in value.casefold()
            for value in (message, row.get("raw_text"))
        ):
            return True
    return False


def groq_tool_error(payload):
    raw = payload.get("raw_payload")
    for row in raw if isinstance(raw, list) else [payload]:
        error = row.get("error") if isinstance(row, dict) else None
        if not isinstance(error, dict):
            continue
        message = error.get("message")
        if (
            error.get("code") == "tool_use_failed"
            and isinstance(message, str)
            and "not in request.tools" in message
        ):
            return True
    return False


class Gateway:
    def __init__(
        self,
        store,
        client,
        configuration=None,
        clock=time.monotonic,
        sleep=asyncio.sleep,
        free_wait_seconds=None,
    ):
        disabled_providers()  # Reject misspelled exclusions before serving requests.
        self.store = store
        self.client = client
        self.providers = (
            configuration if configuration is not None else configured_providers()
        )
        # The strong profile can mix local and hosted models without changing
        # the existing local-only/default route configuration.
        self.strong_providers = (
            configuration
            if configuration is not None
            else self.providers
            if os.environ.get("TWT_OLLAMA_MODEL")
            else hosted_providers()
        )
        self.clock = clock
        self.calls = defaultdict(deque)
        # Single short-TTL cooldown map: key -> (retry_at, reason, wait).
        # wait=True entries (429, transport) may sleep then retry; the
        # rest skip the model outright. Later deadlines win on overlap.
        self.cooldowns = {}
        # (provider, model) -> smallest estimated size upstream rejected with HTTP 413.
        self.too_large = {}
        # (provider, model) -> TPM limit Groq stated in an error body.
        self.tpm_limits = {}
        self.google_signatures = {}
        self.lock = asyncio.Lock()
        self.sleep = sleep
        if free_wait_seconds is None:
            free_wait_seconds = float(os.environ.get("TWT_FREE_WAIT_SECONDS", "60"))
            if not 0 <= free_wait_seconds <= 60:
                raise ValueError("TWT_FREE_WAIT_SECONDS must be between 0 and 60")
        self.free_wait_seconds = max(0, min(60, free_wait_seconds))
        self.cancelled = set()

    def google_tool_history(self, messages, session):
        # Gemini requires a signature on the first call of each parallel batch.
        # Restore Google's metadata that OpenAI clients may drop. Tool calls
        # made by other providers have no signature, so for Google only they
        # become plain text turns, and their tool results follow as user text.
        history = []
        converted_ids = set()
        info = {"assistant_turns": 0, "tool_results": 0}
        for message in messages:
            if (
                isinstance(message, dict)
                and message.get("role") == "tool"
                and message.get("tool_call_id") in converted_ids
            ):
                content = message.get("content")
                if content is None:
                    content = ""
                elif not isinstance(content, str):
                    content = json.dumps(content, default=str)
                history.append(
                    {
                        "role": "user",
                        "content": f"[tool result {message['tool_call_id']}]: {content}",
                    }
                )
                info["tool_results"] += 1
                continue
            calls = (
                message.get("tool_calls")
                if isinstance(message, dict) and message.get("role") == "assistant"
                else None
            )
            if not isinstance(calls, list) or not calls:
                content = message.get("content") if isinstance(message, dict) else None
                cleaned = strip_leaked_thoughts(content)
                if cleaned is not content and isinstance(message, dict):
                    message = {**message, "content": cleaned}
                history.append(message)
                continue
            restored = []
            for call in calls:
                call_id = call.get("id") if isinstance(call, dict) else None
                if (
                    isinstance(call_id, str)
                    and not google_tool_signature(call)
                    and (
                        signature := self.google_signatures.get(
                            (session or None, call_id)
                        )
                    )
                ):
                    extra = call.get("extra_content")
                    extra = dict(extra) if isinstance(extra, dict) else {}
                    google = extra.get("google")
                    google = dict(google) if isinstance(google, dict) else {}
                    extra["google"] = {**google, "thought_signature": signature}
                    call = {**call, "extra_content": extra}
                restored.append(call)
            if isinstance(restored[0], dict) and google_tool_signature(restored[0]):
                history.append({**message, "tool_calls": restored})
                continue
            lines = []
            for call in restored:
                call = call if isinstance(call, dict) else {}
                function = call.get("function")
                function = function if isinstance(function, dict) else {}
                call_id = call.get("id")
                arguments = function.get("arguments")
                if not isinstance(arguments, str):
                    arguments = json.dumps(arguments, default=str)
                lines.append(
                    f"[tool call {call_id}: {function.get('name')}({arguments})]"
                )
                if isinstance(call_id, str):
                    converted_ids.add(call_id)
            content = strip_leaked_thoughts(message.get("content"))
            parts = [content] if isinstance(content, str) and content else []
            history.append(
                {
                    **{k: v for k, v in message.items() if k != "tool_calls"},
                    "content": "\n".join(parts + lines),
                }
            )
            info["assistant_turns"] += 1
        return history, info

    def remember_google_signatures(self, payload, session):
        for choice in payload["choices"]:
            calls = choice["message"].get("tool_calls")
            for call in calls if isinstance(calls, list) else []:
                call_id = call.get("id") if isinstance(call, dict) else None
                if isinstance(call_id, str) and (
                    signature := google_tool_signature(call)
                ):
                    self.google_signatures[session or None, call_id] = signature
                    if len(self.google_signatures) > GOOGLE_SIGNATURE_CACHE_SIZE:
                        self.google_signatures.pop(next(iter(self.google_signatures)))

    def cool(self, key, ttl, reason, wait):
        """Record a cooldown; the later deadline wins; TTL capped short."""
        deadline = self.clock() + min(ttl, COOLDOWN_TTL_MAX_SECONDS)
        entry = self.cooldowns.get(key)
        if entry is None or deadline > entry[0]:
            self.cooldowns[key] = (deadline, reason, wait)

    def model_block(self, provider, model, size):
        """Return (reason, hard) when per-model state rules the model out, else None.

        Read-only. Rate waits (RPM, Retry-After, transport) stay with reserve().
        """
        key = (provider["id"], model["id"])
        limit = self.tpm_limits.get(key, model.get("tpm"))
        if limit is not None and size > limit:
            return (
                f"request too large: ~{size} tokens exceeds {limit} TPM limit",
                False,
            )
        if key in self.too_large and size >= self.too_large[key]:
            return (
                f"request too large: HTTP 413 seen at ~{self.too_large[key]} tokens",
                False,
            )
        entry = self.cooldowns.get(key)
        if (
            entry is not None
            and entry[0] > self.clock()
            and not entry[2]
            and (entry[1] != "paid attempt refused at $0 cap" or not model["free"])
        ):
            return entry[1], True
        return None

    def _has_next_catalog_model(self, provider, ranked, trace, hallucinated):
        # A refused model is skipped by its cooldown; try the next
        # eligible catalog model from the same provider, bounded.
        attempted = {
            (attempt["provider"], attempt["model"])
            for attempt in trace["attempts"]
            if attempt["provider"] == provider["id"]
        }
        if len(attempted) >= STRONG_CANDIDATE_ATTEMPTS_PER_PROVIDER:
            return False
        return any(
            (provider["id"], candidate["id"]) not in attempted
            and (provider["id"], candidate["id"]) not in hallucinated
            for candidate in ranked
        )

    async def reserve(
        self, model, key, budget, remaining, *, defer_retry_after=False, retry_cost=None
    ):
        waited = 0
        while True:
            async with self.lock:
                if budget is not None and not model["free"]:
                    spent = self.store.spend_today()
                    if (
                        spent >= budget
                        or (retry_cost is not None and spent + retry_cost > budget)
                        or model["input_price"] is None
                        or model["output_price"] is None
                    ):
                        return (
                            "daily budget reached or paid model price unknown",
                            waited,
                            None,
                        )
                current = self.clock()
                entry = self.cooldowns.get(key)
                if (
                    entry is not None
                    and entry[0] > current
                    and not entry[2]
                    and (
                        entry[1] != "paid attempt refused at $0 cap"
                        or not model["free"]
                    )
                ):
                    return entry[1], waited, None
                wait_until, wait_reason = 0, "Retry-After cooldown"
                if entry is not None and entry[0] > current and entry[2]:
                    # Only a 429 entry ("Retry-After cooldown") may skip
                    # the wait on a routed request; a transport entry
                    # still sleeps it out, as before.
                    if defer_retry_after and entry[1] == "Retry-After cooldown":
                        return entry[1], waited, None
                    wait_until, wait_reason = entry[0], entry[1]
                window = self.calls[key]
                while window and window[0] <= current - 60:
                    window.popleft()
                delay = max(0, wait_until - current)
                reason = wait_reason
                if model.get("rpm") is not None and len(window) >= model["rpm"]:
                    delay = (
                        max(delay, window[0] + 60 - current) if window else float("inf")
                    )
                    reason = "local RPM limit"
                if not delay:
                    window.append(current)
                    return None, waited, current
            if not model["free"] or delay > remaining - waited:
                return reason, waited, None
            await self.sleep(delay)
            waited += delay

    async def complete(
        self,
        body,
        privacy="standard",
        session=None,
        trace_id=None,
        disconnected=None,
        max_cost=None,
        queue_phase=None,
    ):
        trace_id = trace_id or str(uuid.uuid4())
        if not self.store.reserve_trace(trace_id):
            return (
                {"error": {"message": "Trace ID already used"}},
                409,
                {"X-Cost-Usd": "0"},
            )
        dispatch = {"started": False}
        try:
            return await self._complete(
                body,
                privacy,
                session,
                trace_id,
                disconnected,
                dispatch,
                max_cost,
                queue_phase,
            )
        except BaseException:
            if not dispatch["started"]:
                self.store.release_trace(trace_id)
            raise

    async def _complete(
        self,
        body,
        privacy,
        session,
        trace_id,
        disconnected,
        dispatch,
        max_cost,
        queue_phase,
    ):
        started = self.clock()
        original_body = dict(body)
        body = {**body, "stream": False}
        body.pop("stream_options", None)
        trace = {
            "trace_id": trace_id or str(uuid.uuid4()),
            "timestamp": now(),
            "route": body.get("model", "default"),
            "routing_decision": body.get("routing_decision"),
            "privacy": privacy,
            "session_id": session,
            "provider": None,
            "model": None,
            "attempts": [],
            "http_status": 503,
            "latency_ms": 0,
            "prompt_tokens": None,
            "completion_tokens": None,
            "reasoning_tokens": None,
            "visible_tokens": None,
            "cost_usd": None,
            "known_cost_usd": 0,
            "cost_complete": False,
            "flags": [],
            "request": original_body,
            "response": None,
        }
        if queue_phase is not None:
            trace["queue_phase"] = queue_phase
        selections = body.get("provider_models", {})
        if (
            not isinstance(selections, dict)
            or any(
                key not in {p["id"] for p in self.providers}
                or not isinstance(value, str)
                or not value.strip()
                for key, value in selections.items()
            )
            or (
                selections
                and body.get("model", "default") not in ("default", "route:default")
            )
        ):
            trace.update(
                http_status=400,
                cost_usd=0,
                cost_complete=True,
                response={
                    "error": {
                        "message": "provider_models must map configured providers to nonempty model IDs on the default route"
                    }
                },
            )
            self.store.save_trace(trace)
            return trace["response"], 400, trace_headers(trace)
        # provider_reasoning_effort is not supported: callers set a
        # single top-level reasoning_effort when the provider needs
        # one. The field is stripped from upstream payloads below
        # alongside provider_models so routing-only keys never leak.
        route_providers = self.providers
        if body.get("model") == "route:strong":
            # route:strong candidates come from the synced catalog, not
            # from a hand-set per-provider model. TWT_STRONG_MODELS is
            # no longer read; see eligible_models(). The local Ollama
            # model keeps its configured name because Ollama has no
            # catalog row.
            route_providers = list(self.strong_providers)
            local_model = os.environ.get("TWT_OLLAMA_STRONG_MODEL")
            if local_model:
                route_providers = [
                    {
                        "id": "ollama",
                        "base_url": f"{OLLAMA_URL}/v1",
                        "local_model": local_model,
                        "strict": True,
                        "trains_on_free_tier": False,
                    }
                ] + [p for p in route_providers if p["id"] != "ollama"]
            allowed = {p["id"] for p in route_providers} - disabled_providers()
            catalog = [m for m in self.store.models() if m["provider"] in allowed]
        else:
            catalog = catalog_models(self.store, self.providers)
        if queue_phase in ("google", "nebius"):
            route_providers = [p for p in route_providers if p["id"] == queue_phase]
        absent = set()
        routed = trace["route"] in ROUTED_MODELS
        response_payload = None
        context = None
        budget = os.environ.get("TWT_DAILY_BUDGET_USD")
        if budget is not None:
            try:
                budget = float(budget)
                if not 0 <= budget < float("inf"):
                    raise ValueError
            except ValueError:
                trace["response"] = {
                    "error": {
                        "message": "TWT_DAILY_BUDGET_USD must be a finite nonnegative number"
                    }
                }
                trace["http_status"] = 500
                self.store.save_trace(trace)
                return trace["response"], 500, trace_headers(trace)
        ordered = order_providers(route_providers, catalog, body, privacy, queue_phase)
        if body.get("model") == "route:strong":
            # Strong order is the configured provider order; the
            # explicitly configured local model leads the waterfall.
            # Paid candidates only (#1495 excludes free fallbacks).
            config_order = [p["id"] for p in route_providers]
            rank = {pid: idx for idx, pid in enumerate(config_order)}
            ordered.sort(key=lambda provider: rank.get(provider["id"], len(rank)))
        pending = deque(ordered)
        retried = set()
        rate_deadlines = []
        hard_failure = False
        names_models = set()
        # Models that called a tool absent from this request's tools; the failure
        # depends on this request's messages, so it never outlives the request.
        hallucinated = set()
        replayed = False
        waited = 0
        length_retry = None
        queue_attempted = defaultdict(set)
        while (
            length_retry
            or pending
            or (
                routed
                and not queue_phase
                and rate_deadlines
                and not hard_failure
                and not replayed
            )
        ):
            if trace["trace_id"] in self.cancelled or (
                disconnected and await disconnected()
            ):
                response_payload = {
                    "error": {
                        "message": "Client disconnected",
                        "type": "client_disconnected",
                    }
                }
                trace["http_status"] = 499
                break
            if not pending and length_retry is None:
                delay = min(
                    max(0, min(rate_deadlines) - self.clock()),
                    self.free_wait_seconds - waited,
                )
                if delay > 0:
                    await self.sleep(delay)
                    waited += delay
                pending.extend(ordered)
                replayed = True
                continue
            retrying_length = length_retry is not None
            retry_limits = retry_cost = None
            if retrying_length:
                provider, retry_model, retry_limits, retry_cost = length_retry
                length_retry = None
            else:
                provider = pending.popleft()
            attempt = {
                "provider": provider["id"],
                "model": None,
                "called": False,
                "timestamp": now(),
                "reason": "",
                "http_status": None,
                "latency_ms": 0,
                "request": None,
                "response": None,
                "prompt_tokens": None,
                "completion_tokens": None,
                "reasoning_tokens": None,
                "cost_usd": None,
            }
            trace["attempts"].append(attempt)
            if provider["id"] in disabled_providers():
                attempt["reason"] = "disabled by account policy"
                continue
            missing_keys = missing(provider)
            if missing_keys:
                absent.update(missing_keys)
                attempt["reason"] = "missing credentials: " + ", ".join(missing_keys)
                continue
            if privacy == "strict" and (
                not provider["strict"] or provider["trains_on_free_tier"] is not False
            ):
                attempt["reason"] = "strict privacy excluded"
                continue
            candidates = eligible_models(catalog, provider, body, queue_phase)
            if retrying_length:
                candidates = [m for m in candidates if m["id"] == retry_model]
            if not candidates:
                attempt["reason"] = (
                    "no synced eligible chat model matching requested model/free-tier/tools/JSON capabilities; run twt sync"
                )
                continue
            size = estimate_request_tokens({**body, **(retry_limits or {})})
            ranked = sorted(candidates, key=model_rank)
            # Fall back only within the top model's free/paid class so a provider
            # ordered as free never reaches a paid model ahead of other free providers.
            ranked = [m for m in ranked if m["free"] == ranked[0]["free"]]
            attempt["model"] = ranked[0]["id"]
            google_history = None
            if provider["id"] == "google":
                google_history, conversion = self.google_tool_history(
                    body.get("messages", []), session
                )
                if conversion["assistant_turns"]:
                    attempt["tool_history_conversion"] = {
                        **conversion,
                        "reason": "unsigned tool calls from other providers sent to Google as text",
                    }
            if "local_model" in provider:
                try:
                    await require_local_ollama(self.client)
                except (httpx.HTTPError, ValueError):
                    attempt["reason"] = (
                        "local Ollama unavailable or cloud not disabled; check OLLAMA_NO_CLOUD=1"
                    )
                    # The probe sends no request, so this is a skip like a missing credential.
                    continue
            attempted = queue_attempted[provider["id"]]
            blocked = []
            model = None
            # Prefer models this request has not tried yet, but fall back to
            # a tried model when nothing untried remains: a single-model
            # provider must stay retryable after its cooldown lapses
            # (the rate-limit replay depends on it).
            untried_exists = any(
                candidate["id"] not in attempted
                and (provider["id"], candidate["id"]) not in hallucinated
                for candidate in ranked
            )
            for candidate in ranked:
                if (provider["id"], candidate["id"]) in hallucinated:
                    continue
                if candidate["id"] in attempted and untried_exists:
                    continue
                block = self.model_block(provider, candidate, size)
                if (
                    queue_phase
                    and candidate.get("context_length")
                    and size > candidate["context_length"]
                ):
                    block = (
                        f"request too large: ~{size} tokens exceeds model context",
                        False,
                    )
                if block is None:
                    model = candidate
                    break
                blocked.append((candidate, block))
            if model is None:
                if not blocked:
                    attempt["reason"] = (
                        "no untried eligible queue model"
                        if queue_phase
                        else "every model called a tool not in request.tools"
                    )
                elif len(blocked) == 1:
                    attempt["reason"] = blocked[0][1][0]
                else:
                    attempt["reason"] = "; ".join(
                        f"{candidate['id']}: {reason}"
                        for candidate, (reason, _) in blocked
                    )
                    names_models.add(id(attempt))
                if any(hard for _, (_, hard) in blocked):
                    hard_failure = True
                continue
            attempt["model"] = model["id"]
            key = (provider["id"], model["id"])
            # Track every tried model so a re-queued provider advances to its
            # next candidate instead of retrying the same one. The replay path
            # still works: with nothing untried left, selection falls back
            # to the tried model above.
            attempted.add(model["id"])
            if queue_phase:
                # Queue phases advance by candidate, regardless of how the last
                # attempt failed. All attempts still share one request ceiling.
                if len(attempted) < STRONG_CANDIDATE_ATTEMPTS_PER_PROVIDER and any(
                    candidate["id"] not in attempted for candidate in ranked
                ):
                    pending.appendleft(provider)
            reason, delay, reservation = await self.reserve(
                model,
                key,
                budget,
                0 if queue_phase else self.free_wait_seconds - waited,
                defer_retry_after=routed,
                retry_cost=retry_cost,
            )
            waited += delay
            if reason:
                attempt["reason"] = reason
                if reason == "Retry-After cooldown":
                    rate_deadlines.append(self.cooldowns[key][0])
                elif reason not in (
                    "daily budget reached or paid model price unknown",
                    "local RPM limit",
                ):
                    hard_failure = True
                continue
            ready = False
            try:
                cancelled = trace["trace_id"] in self.cancelled or (
                    disconnected and await disconnected()
                )
                ready = not cancelled
            finally:
                if not ready:
                    async with self.lock:
                        window = self.calls[key]
                        if reservation in window:
                            window.remove(reservation)
            if cancelled:
                attempt["reason"] = "client disconnected before upstream dispatch"
                response_payload = {
                    "error": {
                        "message": "Client disconnected",
                        "type": "client_disconnected",
                    }
                }
                trace["http_status"] = 499
                break
            free_model = (
                model["free"]
                and model["input_price"] == 0
                and model["output_price"] == 0
            )
            attempt["request"] = {**body, **(retry_limits or {}), "model": model["id"]}
            if google_history is not None:
                attempt["request"]["messages"] = google_history
            attempt["request"].pop("provider_models", None)
            attempt["request"].pop("provider_reasoning_effort", None)
            if provider["id"] == "cloudflare":
                attempt["request"]["messages"], dropped = cloudflare_messages(
                    attempt["request"].get("messages")
                )
                if dropped:
                    attempt["content_conversion"] = {
                        "dropped_parts": dropped,
                        "reason": "Workers AI accepts only string content; non-text parts left out",
                    }
            if max_cost is not None and not free_model:
                # Request cost ceiling (X-Max-Cost-Usd): this attempt's worst case plus every
                # earlier called attempt's actual or reserved cost must fit, or it is never sent.
                bound = cost_upper_bound(attempt["request"], model).get(
                    "cost_upper_bound_usd"
                )
                committed = [
                    a["cost_usd"]
                    if a["cost_usd"] is not None
                    else a.get("cost_upper_bound_usd")
                    for a in trace["attempts"]
                    if a["called"]
                ]
                if (
                    bound is None
                    or None in committed
                    or sum(committed) + bound > max_cost
                ):
                    attempt["reason"] = (
                        "request cost ceiling: paid attempt cost cannot be bounded"
                        if bound is None or None in committed
                        else f"request cost ceiling: worst case ${sum(committed) + bound:.9f}"
                        f" exceeds ${max_cost:.9f}"
                    )
                    attempt["request"] = None
                    attempt.pop("content_conversion", None)
                    async with self.lock:
                        window = self.calls[key]
                        if reservation in window:
                            window.remove(reservation)
                    continue
            attempt["called"] = True
            if free_model:
                attempt["cost_usd"] = 0.0
            trace["provider"] = provider["id"]
            trace["model"] = model["id"]
            request_start = self.clock()
            try:
                dispatch["started"] = True
                response = await self.client.post(
                    base_url(provider) + "/chat/completions",
                    headers=headers(provider),
                    json=attempt["request"],
                )
                attempt["http_status"] = response.status_code
                try:
                    payload = response.json()
                except ValueError:
                    payload = {
                        "error": {"message": "Upstream returned a non-JSON response"},
                        "raw_text": response.text,
                    }
                if is_error_list(payload, response.status_code):
                    # Google's OpenAI-compatible endpoint wraps errors as [{"error": ...}].
                    payload = payload[0]
                if not isinstance(payload, dict):
                    payload = {
                        "error": {"message": "Upstream returned a non-object response"},
                        "raw_payload": payload,
                    }
                attempt["response"] = payload
                attempt.update(usage(payload))
                if (
                    model["input_price"] is not None
                    and model["output_price"] is not None
                    and attempt["prompt_tokens"] is not None
                    and attempt["completion_tokens"] is not None
                ):
                    attempt["cost_usd"] = (
                        attempt["prompt_tokens"] * model["input_price"]
                        + attempt["completion_tokens"] * model["output_price"]
                    )
                details = tpm_details(payload) if provider["id"] == "groq" else None
                if details:
                    self.tpm_limits[key] = details[0]
                if response.status_code == 413 and provider["id"] == "groq":
                    # Size-specific, so never retried: remember the size and route on.
                    self.too_large[key] = min(self.too_large.get(key, size), size)
                    attempt["reason"] = "upstream HTTP 413 request too large"
                    continue
                if response.status_code == 429:
                    cooldown = upstream_cooldown(
                        response, payload, provider["id"] == "openrouter"
                    )
                    if (
                        details
                        and None not in details[:3]
                        and (details[1] + details[2] > details[0])
                    ):
                        # Groq states the exact wait; it replaces the 60s default.
                        cooldown = details[3] or cooldown
                    self.cool(key, cooldown, "Retry-After cooldown", True)
                    rate_deadlines.append(self.cooldowns[key][0])
                    if not routed and model["free"] and key not in retried:
                        retried.add(key)
                        pending.appendleft(provider)
                if response.status_code in OVERLOAD_COOLDOWN_STATUSES:
                    self.cool(
                        key, overload_cooldown(response), "overload cooldown", False
                    )
                if response.status_code == 429:
                    attempt["reason"] = (
                        f"upstream HTTP 429; cooldown {round(cooldown)}s"
                    )
                    if (
                        routed
                        and not queue_phase
                        and self._has_next_catalog_model(
                            provider, ranked, trace, hallucinated
                        )
                    ):
                        pending.appendleft(provider)
                    continue
                if response.status_code >= 500:
                    attempt["reason"] = f"upstream HTTP {response.status_code}"
                    continue
                if response.status_code == 410:
                    self.store.retire_model(*key)
                if response.status_code in MODEL_UNAVAILABLE_STATUSES:
                    self.cool(
                        key,
                        MODEL_UNAVAILABLE_COOLDOWN_SECONDS,
                        "model unavailable cooldown",
                        False,
                    )
                    attempt["reason"] = (
                        f"upstream model unavailable (HTTP {response.status_code})"
                    )
                    if (
                        routed
                        and not queue_phase
                        and self._has_next_catalog_model(
                            provider, ranked, trace, hallucinated
                        )
                    ):
                        pending.appendleft(provider)
                    continue
                if response.status_code == 402 or payment_required(payload):
                    attempt["reason"] = (
                        f"upstream payment required (HTTP {response.status_code})"
                    )
                    continue
                refusal = refused_before_usage(payload)
                if response.status_code == 403 and refusal is not None:
                    attempt["cost_usd"] = 0.0
                    attempt["refused_before_usage"] = True
                    attempt["reason"] = refusal
                    self.cool(
                        key,
                        KEY_LIMIT_COOLDOWN_SECONDS,
                        "paid attempt refused at $0 cap",
                        False,
                    )
                    if routed:
                        self.cool(
                            key,
                            MODEL_UNAVAILABLE_COOLDOWN_SECONDS,
                            "model unavailable cooldown",
                            False,
                        )
                        if not queue_phase and self._has_next_catalog_model(
                            provider, ranked, trace, hallucinated
                        ):
                            pending.appendleft(provider)
                        continue
                    response_payload = payload
                    trace["http_status"] = response.status_code
                    break
                if (
                    provider["id"] == "google"
                    and response.status_code == 400
                    and google_signature_error(payload)
                ):
                    attempt["reason"] = "upstream Google HTTP 400: thought_signature"
                    continue
                if (
                    routed
                    and provider["id"] == "groq"
                    and response.status_code == 400
                    and groq_tool_error(payload)
                ):
                    hallucinated.add(key)
                    attempt["reason"] = (
                        "upstream Groq HTTP 400: model called a tool not in request.tools"
                    )
                    if not queue_phase and any(
                        (provider["id"], m["id"]) not in hallucinated for m in ranked
                    ):
                        pending.appendleft(provider)
                    continue
                if response.status_code >= 400:
                    if routed:
                        attempt["reason"] = f"upstream HTTP {response.status_code}"
                        if (
                            response.status_code == 400
                            and not queue_phase
                            and trace["route"] == "route:strong"
                        ):
                            # A 400 on a strong request can be model-specific
                            # (a non-chat catalog entry such as a music or
                            # guard model rejecting a chat call) rather than
                            # request-shaped. Advance within the provider,
                            # bounded, like 429/403/404. Default requests keep
                            # the one-shot 400 contract.
                            if self._has_next_catalog_model(
                                provider, ranked, trace, hallucinated
                            ):
                                pending.appendleft(provider)
                        if response.status_code in MODEL_REFUSAL_STATUSES:
                            self.cool(
                                key,
                                MODEL_UNAVAILABLE_COOLDOWN_SECONDS,
                                "model unavailable cooldown",
                                False,
                            )
                            if not queue_phase and self._has_next_catalog_model(
                                provider, ranked, trace, hallucinated
                            ):
                                pending.appendleft(provider)
                        continue
                    attempt["reason"] = (
                        f"non-retryable upstream HTTP {response.status_code}"
                    )
                    response_payload = payload
                    trace["http_status"] = response.status_code
                    break
                if (
                    not isinstance(payload.get("choices"), list)
                    or not payload["choices"]
                    or any(
                        not isinstance(c, dict)
                        or not isinstance(c.get("message"), dict)
                        for c in payload["choices"]
                    )
                ):
                    attempt["reason"] = "invalid upstream chat response"
                    continue
                # Strip thought-block leaks from the live payload before
                # judging it: Gemma-style models emit literal
                # <thought>...</thought> text with no tool calls, which is
                # unusable to a coding agent. Stripped thought-only turns
                # fall into the empty branch below and advance.
                for choice in payload["choices"]:
                    message = choice.get("message")
                    if not isinstance(message, dict):
                        continue
                    cleaned = strip_leaked_thoughts(message.get("content"))
                    if cleaned is not message.get("content"):
                        choice["message"] = {**message, "content": cleaned}
                empty = [
                    c
                    for c in payload["choices"]
                    if not (
                        (
                            isinstance(c["message"].get("content"), str)
                            and c["message"]["content"].strip()
                        )
                        or (
                            isinstance(c["message"].get("tool_calls"), list)
                            and c["message"]["tool_calls"]
                        )
                        or (
                            isinstance(c["message"].get("function_call"), dict)
                            and c["message"]["function_call"]
                        )
                    )
                ]
                if empty:
                    attempt["reason"] = (
                        "upstream assistant message has no content, tool_calls or function_call"
                    )
                    if any(c.get("finish_reason") == "length" for c in empty):
                        # Reasoning models (Groq gpt-oss) can spend the whole output budget thinking.
                        attempt["reason"] += (
                            " (finish_reason length: the output token budget ran out"
                            " before any visible output; raise max_tokens or lower"
                            " reasoning effort)"
                        )
                    if (
                        provider["id"] == "nebius"
                        and not queue_phase
                        and not retrying_length
                        and response.status_code == 200
                        and all(
                            c.get("finish_reason") == "length"
                            for c in payload["choices"]
                        )
                        and len(empty) == len(payload["choices"])
                        and (
                            limits := nebius_length_retry(
                                attempt["request"], model, attempt["prompt_tokens"]
                            )
                        )
                    ):
                        cost = 0
                        if budget is not None and not model["free"]:
                            prior = [
                                a["cost_usd"]
                                if a["cost_usd"] is not None
                                else a.get("cost_upper_bound_usd")
                                for a in trace["attempts"]
                                if a["called"] and a is not attempt
                            ]
                            bound = cost_upper_bound(
                                {**attempt["request"], **limits}, model, attempt
                            ).get("cost_upper_bound_usd")
                            if (
                                bound is None
                                or None in prior
                                or attempt["cost_usd"] is None
                            ):
                                cost = float("inf")
                            else:
                                cost = sum(prior) + attempt["cost_usd"] + bound
                        length_retry = provider, model["id"], limits, cost
                    elif (
                        routed
                        and not queue_phase
                        and self._has_next_catalog_model(
                            provider, ranked, trace, hallucinated
                        )
                    ):
                        pending.appendleft(provider)
                    continue
                if routed and unoffered_tool_names(body, payload):
                    # Same handling as Groq's own 400 for this (#1447), for providers that
                    # return the bad call with HTTP 200. The attempt keeps its cost.
                    hallucinated.add(key)
                    attempt["reason"] = (
                        "upstream HTTP 200: model called a tool not in request.tools"
                    )
                    if not queue_phase and any(
                        (provider["id"], m["id"]) not in hallucinated for m in ranked
                    ):
                        pending.appendleft(provider)
                    continue
                normalize_tool_arguments(payload)
                bound_tool_calls(payload)
                attempt["reason"] = "success"
                if provider["id"] == "google":
                    self.remember_google_signatures(payload, session)
                trace.update(usage(payload))
                trace.update(
                    provider=provider["id"],
                    model=model["id"],
                    http_status=response.status_code,
                )
                context = model["context_length"]
                if "local_model" in provider:
                    context = (
                        await ollama_running_context(self.client, model["id"])
                        or context
                    )
                response_payload = payload
                break
            except httpx.RequestError as error:
                attempt["reason"] = (
                    "timeout"
                    if isinstance(error, httpx.TimeoutException)
                    else "upstream connection error"
                )
                if model["free"]:
                    self.cool(key, 300, "transport failure cooldown", True)
                if (
                    routed
                    and not queue_phase
                    and self._has_next_catalog_model(
                        provider, ranked, trace, hallucinated
                    )
                ):
                    pending.appendleft(provider)
            finally:
                if attempt["http_status"] != 429:
                    hard_failure = True
                attempt["latency_ms"] = (self.clock() - request_start) * 1000
                if not model["free"] and attempt["cost_usd"] is None:
                    attempt.update(cost_upper_bound(attempt["request"], model, attempt))
        if response_payload is None:
            reasons = "; ".join(
                f"{a['provider']} ({a['model']}): {a['reason']}"
                if a["model"] and id(a) not in names_models
                else f"{a['provider']}: {a['reason']}"
                for a in trace["attempts"]
            )
            message = "No provider available. " + reasons
            if absent:
                message += ". Missing environment variables: " + ", ".join(
                    sorted(absent)
                )
            response_payload = {
                "error": {"message": message, "type": "no_provider_available"}
            }
            if routed:
                response_payload["error"]["rate_limited_only"] = (
                    bool(rate_deadlines) and not hard_failure
                )
                response_payload["error"]["attempts"] = [
                    {
                        field: attempt[field]
                        for field in (
                            "provider",
                            "model",
                            "called",
                            "http_status",
                            "reason",
                        )
                    }
                    for attempt in trace["attempts"]
                ]
            trace["http_status"] = (
                502 if any(a["called"] for a in trace["attempts"]) else 503
            )
        trace["response"] = response_payload
        called = [a for a in trace["attempts"] if a["called"]]
        trace["known_cost_usd"] = sum(
            a["cost_usd"] for a in called if a["cost_usd"] is not None
        )
        trace["cost_complete"] = (bool(called) or trace["http_status"] == 499) and all(
            a["cost_usd"] is not None for a in called
        )
        trace["cost_usd"] = trace["known_cost_usd"] if trace["cost_complete"] else None
        # An overloaded paid attempt (e.g. Nebius HTTP 529) reports no usage; the
        # provider's billing for it is unknown, so it stays unknown, never zero.
        # No provider was called (e.g. every provider skipped): nothing was billed.
        trace["billing_status"] = (
            "complete"
            if trace["cost_complete"]
            else "unknown_paid_attempt"
            if called
            else "none"
        )
        trace["overloaded_attempts"] = [
            {
                "provider": a["provider"],
                "model": a["model"],
                "http_status": a["http_status"],
                "cost_known": a["cost_usd"] is not None,
            }
            for a in called
            if a["http_status"] in OVERLOAD_STATUSES
        ]
        if (
            trace["http_status"] == 502
            and trace["overloaded_attempts"]
            and isinstance(response_payload.get("error"), dict)
        ):
            response_payload["error"]["billing_status"] = trace["billing_status"]
            response_payload["error"]["overloaded_attempts"] = trace[
                "overloaded_attempts"
            ]
        reserves = [
            a["cost_usd"]
            if a["cost_usd"] is not None
            else a.get("cost_upper_bound_usd")
            for a in called
        ]
        if (
            called
            and not trace["cost_complete"]
            and all(value is not None for value in reserves)
        ):
            trace.update(cost_upper_bound_usd=sum(reserves), cost_basis="upper_bound")
        trace["latency_ms"] = (self.clock() - started) * 1000
        trace["flags"] = flags_for(self.store, trace, context)
        self.store.save_trace(trace)
        self.cancelled.discard(trace["trace_id"])
        return response_payload, trace["http_status"], trace_headers(trace)


def create_app(store=None, client=None, configuration=None):
    storage = store or Store()
    strong_configuration = (
        (
            configured_providers()
            if os.environ.get("TWT_OLLAMA_MODEL")
            else hosted_providers()
        )
        if configuration is None
        else configuration
    )
    configuration = configured_providers() if configuration is None else configuration
    http = client or httpx.AsyncClient(
        timeout=30,
        trust_env=not (
            os.environ.get("TWT_OLLAMA_STRONG_MODEL")
            or any("local_model" in p for p in configuration)
        ),
    )
    gateway = Gateway(storage, http, configuration)
    gateway.strong_providers = strong_configuration

    @asynccontextmanager
    async def lifespan(app):
        yield
        if client is None:
            await http.aclose()
        if store is None:
            storage.close()

    app = FastAPI(title="TokensWithTaste", lifespan=lifespan)

    @app.get("/v1/models")
    async def models():
        return {
            "object": "list",
            # Clients that need a hard spend bound check this before sending X-Max-Cost-Usd.
            "features": ["request_cost_ceiling", "task_routing", QUEUE_ROUTE_FEATURE],
            "data": [
                {
                    "id": f"{m['provider']}/{m['id']}",
                    "object": "model",
                    "owned_by": m["provider"],
                    "provider": m["provider"],
                    "model_id": m["id"],
                    "free": bool(m.get("free", False)),
                    "tools": bool(m.get("tools", False)),
                    "chat": bool(m.get("chat", True)),
                    "context_length": m.get("context_length"),
                    "max_output_tokens": m.get("max_output_tokens"),
                    "input_price": m.get("input_price"),
                    "output_price": m.get("output_price"),
                }
                for m in catalog_models(storage, gateway.providers)
                if m["chat"] and not m["id"].endswith(":batch")
            ],
        }

    @app.get("/v1/catalog")
    async def catalog():
        return {
            "object": "list",
            "data": [
                m
                for m in catalog_models(storage, gateway.providers)
                if not m["id"].endswith(":batch")
            ],
        }

    @app.post("/v1/chat/completions")
    async def complete(request: Request):
        origin = request.headers.get("origin")
        if origin is not None and not loopback_origin(origin):
            return error_response("Only loopback origins are allowed", 403)
        if (
            request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            != "application/json"
        ):
            return error_response("Content-Type must be application/json", 415)
        try:
            body = await request.json()
        except ValueError:
            return error_response("Invalid JSON", 400)
        if (
            not isinstance(body, dict)
            or not isinstance(body.get("messages"), list)
            or not body["messages"]
            or not isinstance(body.get("model", "default"), str)
            or (
                "response_format" in body
                and not isinstance(body["response_format"], dict)
            )
        ):
            return error_response(
                "Expected a model string, nonempty messages list and response_format object",
                400,
            )
        privacy = request.headers.get("X-Privacy", "standard").lower()
        if privacy not in ("standard", "strict"):
            return error_response("X-Privacy must be standard or strict", 400)
        trace_id = request.headers.get("X-Trace-Id")
        if trace_id is not None:
            try:
                trace_id = str(uuid.UUID(trace_id))
            except ValueError:
                return error_response("X-Trace-Id must be a UUID", 400)
        max_cost = request.headers.get("X-Max-Cost-Usd")
        if max_cost is not None:
            try:
                max_cost = float(max_cost)
                if not 0 <= max_cost < float("inf"):
                    raise ValueError
            except ValueError:
                return error_response(
                    "X-Max-Cost-Usd must be a finite nonnegative number", 400
                )
        if "routing_decision" not in body and request.headers.get("X-Routing-Decision"):
            body["routing_decision"] = request.headers.get("X-Routing-Decision")
        queue_phase = request.headers.get("X-TwT-Queue-Phase")
        if queue_phase is not None and (
            queue_phase not in ("free", "google", "nebius")
            or body.get("model", "default") not in ROUTED_MODELS
            or body.get("provider_models")
            or max_cost is None
            or (queue_phase == "free" and max_cost != 0)
            or (queue_phase in ("google", "nebius") and max_cost <= 0)
        ):
            return error_response(
                "X-TwT-Queue-Phase needs an unpinned route and a matching cost ceiling "
                "(free: $0, google/nebius: positive)",
                400,
            )
        payload, status, response_headers = await gateway.complete(
            body,
            privacy,
            request.headers.get("X-Session-Id"),
            trace_id,
            request.is_disconnected,
            max_cost,
            queue_phase,
        )
        return JSONResponse(payload, status_code=status, headers=response_headers)

    @app.post("/v1/receipts")
    async def receipts(request: Request):
        origin = request.headers.get("origin")
        if origin is not None and not loopback_origin(origin):
            return error_response("Only loopback origins are allowed", 403)
        try:
            body = await request.json()
            ids = body["trace_ids"]
            if not isinstance(ids, list) or len(ids) > 1000:
                raise ValueError
            ids = list(dict.fromkeys(str(uuid.UUID(value)) for value in ids))
        except (ValueError, TypeError, KeyError, AttributeError):
            return error_response("Expected at most 1000 UUID trace_ids", 400)
        result = []
        for trace_id in ids:
            trace = storage.trace(trace_id)
            if trace is None:
                if body.get("cancel") is True:
                    gateway.cancelled.add(trace_id)
                continue
            receipt = {
                key: trace.get(key)
                for key in (
                    "trace_id",
                    "provider",
                    "model",
                    "cost_usd",
                    "cost_complete",
                    "prompt_tokens",
                    "completion_tokens",
                    "http_status",
                    "cost_upper_bound_usd",
                    "cost_basis",
                    "billing_status",
                    "overloaded_attempts",
                )
            }
            # Receipt tokens cover every dispatched attempt, not just the
            # successful reply. Keep response-level trace usage unchanged for
            # response quality flags, but reconcile receipts with the report.
            attempts = [a for a in trace["attempts"] if a["called"]]
            receipt["usage_complete"] = bool(attempts) and all(
                a.get(field) is not None
                for a in attempts
                for field in ("prompt_tokens", "completion_tokens")
            )
            for field in ("prompt_tokens", "completion_tokens"):
                known = sum(a.get(field) or 0 for a in attempts)
                receipt["known_" + field] = known
                receipt[field] = (
                    known
                    if attempts and all(a.get(field) is not None for a in attempts)
                    else None
                )
            result.append(receipt)
        return {"receipts": result}

    return app
