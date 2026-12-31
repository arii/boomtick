import asyncio
import json
import math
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
from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse

from .audit import flags_for, usage
from .catalog import (
    base_url,
    capability_tier,
    catalog_models,
    configured_providers,
    disabled_providers,
    headers,
    missing,
    ollama_running_context,
    provider_names,
    refresh_catalog,
    require_local_ollama,
    resolve_model,
)
from .costs import cost_upper_bound, openai_usage_cost
from .observability import receipt_for_trace, window_report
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


def retry_seconds(value, default=60):
    try:
        seconds = float(value)
        return max(0, seconds) if seconds < float("inf") else default
    except (TypeError, ValueError):
        try:
            return max(
                0, (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
            )
        except (TypeError, ValueError, OverflowError):
            return default


OVERLOAD_STATUSES = (503, 529)
MIN_FAILURE_COOLDOWN_SECONDS = 60
MODEL_UNAVAILABLE_STATUSES = (404, 410)
MODEL_UNAVAILABLE_COOLDOWN_SECONDS = 300
# A refused catalog candidate is one model, not a whole provider:
# HTTP 403 joins 404/410 as a model-specific refusal.
MODEL_REFUSAL_STATUSES = (403,) + MODEL_UNAVAILABLE_STATUSES
# The cascade may try the next eligible catalog model from the
# same provider, bounded so one request cannot walk a whole
# catalog (hundreds of rows) when the provider refuses every model.
CANDIDATE_ATTEMPTS_PER_PROVIDER = 5
FACTORY_TASKS = ("factory:review", "factory:issue_brief", "factory:triage")
ROUTE_TIERS = {
    "default": "strong",
    "route:default": "strong",
    "route:coding": "coding",
    "route:strong": "strong",
    "route:fast": "fast",
}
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
    return (
        blended_price(model),
        model["input_price"] if model["input_price"] is not None else float("inf"),
        model["id"],
    )


def order_providers(providers, catalog, body, privacy, covered=None):
    def callable_provider(provider):
        return (
            bool(eligible_models(catalog, provider, body))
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
        best_model = min(eligible_models(catalog, provider, body), key=model_rank)
        best = model_rank(best_model)
        # A credit-covered provider costs the caller nothing, so it ranks
        # ahead of uncovered ones (#1631); without a `covered` callback the
        # ordering is exactly (price, input) as before.
        credit = 0 if covered is not None and covered(provider, best_model) else 1
        # (credit, price, input): ties keep configured provider order via the
        # stable sort below. Unknown prices are inf, so they sort last.
        return (credit, best[0], best[1])

    ranked = iter(sorted([p for p in providers if callable_provider(p)], key=rank))
    return [next(ranked) if callable_provider(p) else p for p in providers]


def trace_headers(trace):
    headers = {
        "X-Trace-Id": trace["trace_id"],
        "X-Provider-Used": trace["provider"] or "none",
        "X-Cost-Usd": str(trace["cost_usd"])
        if trace["cost_usd"] is not None
        else "unknown",
        "X-Audit-Flags": ",".join(trace["flags"]),
        "X-Billing-Status": trace.get("billing_status", "unknown"),
    }
    if trace.get("credit_provider"):
        headers["X-Credit-Offer"] = trace["credit_provider"]
    return headers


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


def nonstreaming_body(body):
    body = {**body, "stream": False}
    body.pop("stream_options", None)
    return body


def daily_budget():
    value = os.environ.get("TWT_DAILY_BUDGET_USD")
    if value is None:
        return None
    value = float(value)
    if not 0 <= value < float("inf"):
        raise ValueError
    return value


def eligible_models(catalog, provider, body):
    candidates = [m for m in catalog if m["provider"] == provider["id"] and m["chat"]]
    requested = body.get("model", "default")
    routes = provider.get("routing")
    if requested in ROUTE_TIERS and routes is not None:
        tier = ROUTE_TIERS[requested]
        if tier not in routes:
            return []
        candidates = [m for m in candidates if capability_tier(m) == tier]
    if requested in ("route:strong", "route:coding"):
        size = estimate_request_tokens(body)
        candidates = [
            m
            for m in candidates
            if m["tools"] and (m.get("context_length") or 0) >= size
        ]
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


def request_error_reason(provider, status, payload):
    if status == 400:
        error = payload.get("error")
        message = error.get("message", "") if isinstance(error, dict) else error
        if isinstance(message, str):
            if provider == "google" and "thought_signature" in message.casefold():
                return "upstream Google HTTP 400: thought_signature"
            if (
                provider == "groq"
                and isinstance(error, dict)
                and error.get("code") == "tool_use_failed"
                and "not in request.tools" in message
            ):
                return (
                    "upstream Groq HTTP 400: model called a tool not in request.tools"
                )
    return f"upstream HTTP {status}"


def provider_rejection(status, payload):
    if status in (401, 402):
        return f"HTTP {status}"
    error = payload.get("error")
    if not isinstance(error, dict):
        return None
    metadata = error.get("metadata")
    signals = [error.get("code"), error.get("type")]
    if isinstance(metadata, dict):
        signals.append(metadata.get("limit_source"))
    signals = [value.lower() for value in signals if isinstance(value, str)]
    if status == 403 and any(
        value == "key_limit" or value.endswith("_key_limit") for value in signals
    ):
        return "HTTP 403 key limit"
    if status == 403 and any(
        value in {"invalid_api_key", "authentication_error", "unauthenticated"}
        for value in signals
    ):
        return "HTTP 403 authentication"
    return None


def settle_refusal(attempt):
    status = attempt.get("http_status")
    payload = attempt.get("response")
    if (
        not attempt.get("called")
        or attempt.get("cost_usd") is not None
        or status not in (401, 402, 403)
        or not isinstance(payload, dict)
        or payload.get("usage") is not None
        or any(
            attempt.get(field) is not None
            for field in ("prompt_tokens", "completion_tokens", "reasoning_tokens")
        )
        or not provider_rejection(status, payload)
    ):
        return False
    attempt["cost_usd"] = 0.0
    attempt.pop("cost_basis", None)
    attempt.pop("cost_upper_bound_usd", None)
    return True


def settle_trace_cost(trace):
    called = [a for a in trace["attempts"] if a["called"]]
    known = sum(a["cost_usd"] for a in called if a["cost_usd"] is not None)
    error = (trace.get("response") or {}).get("error")
    complete = (
        bool(called)
        or trace["http_status"] == 499
        or (isinstance(error, dict) and error.get("type") == "session_cap_reached")
    ) and all(a["cost_usd"] is not None for a in called)
    trace.update(
        known_cost_usd=known,
        cost_complete=complete,
        cost_usd=known if complete else None,
        billing_status="complete"
        if complete
        else "unknown_paid_attempt"
        if called
        else "none",
    )
    trace.pop("cost_upper_bound_usd", None)
    trace.pop("cost_basis", None)
    reserves = [
        a["cost_usd"] if a["cost_usd"] is not None else a.get("cost_upper_bound_usd")
        for a in called
    ]
    if called and not complete and all(value is not None for value in reserves):
        trace.update(cost_upper_bound_usd=sum(reserves), cost_basis="upper_bound")
    if isinstance(error, dict) and "billing_status" in error:
        error["billing_status"] = trace["billing_status"]
    return called


def quota_retry_seconds(response, payload, current):
    delay = retry_seconds(response.headers.get("Retry-After"), default=None)
    delays = [] if delay is None else [delay]
    daily = False
    error = payload.get("error")
    details = error.get("details") if isinstance(error, dict) else None
    for detail in details if isinstance(details, list) else ():
        if not isinstance(detail, dict):
            continue
        if (
            isinstance(raw := detail.get("retryDelay"), str)
            and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?s", raw)
            and (seconds := retry_seconds(raw[:-1], default=None)) is not None
        ):
            delays.append(seconds)
        violations = detail.get("violations")
        for violation in violations if isinstance(violations, list) else ():
            if isinstance(violation, dict):
                dimensions = " ".join(
                    str(violation.get(key, ""))
                    for key in ("quotaId", "quotaDimensions")
                ).lower()
                daily |= "perday" in dimensions or "daily" in dimensions
    if delays:
        return max(MIN_FAILURE_COOLDOWN_SECONDS, *delays)
    if daily:
        return max(
            MIN_FAILURE_COOLDOWN_SECONDS,
            quota_reset_at(response, payload, current) - current,
        )
    return MIN_FAILURE_COOLDOWN_SECONDS


def quota_reset_at(response, payload, current):
    error = payload.get("error")
    metadata = error.get("metadata") if isinstance(error, dict) else None
    embedded = metadata.get("headers") if isinstance(metadata, dict) else None
    embedded = {
        key.lower(): value
        for key, value in (embedded.items() if isinstance(embedded, dict) else ())
        if isinstance(key, str)
    }
    for value in (
        response.headers.get("X-RateLimit-Reset"),
        embedded.get("x-ratelimit-reset"),
    ):
        if isinstance(value, str) and re.fullmatch(r"[0-9]{1,16}", value):
            reset = int(value)
            reset = reset / 1000 if reset >= 10**12 else reset
            if reset > current:
                return reset
    return current + 86400


def provider_retry_at(response, payload, current):
    if response.headers.get("Retry-After") is not None:
        return current + retry_seconds(response.headers["Retry-After"], default=86400)
    return quota_reset_at(response, payload, current)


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


def _extract_schema_defs(schema):
    defs = {}
    for container in ("$defs", "definitions"):
        mapping = schema.get(container)
        if isinstance(mapping, dict):
            for name, target in mapping.items():
                if isinstance(target, dict):
                    defs[f"#/{container}/{name}"] = target
    return defs


def _unwrap_nullable_union(node):
    for union_key in ("anyOf", "oneOf"):
        branches = node.get(union_key)
        if not isinstance(branches, list) or len(branches) != 2:
            continue
        null_branches = [b for b in branches if b == {"type": "null"}]
        other_branches = [
            b for b in branches if isinstance(b, dict) and b != {"type": "null"}
        ]
        if len(null_branches) == 1 and len(other_branches) == 1:
            merged = dict(other_branches[0])
            for key, value in node.items():
                if key != union_key:
                    merged.setdefault(key, value)
            return merged
    return node


def _normalize_schema_node(node, defs, seen, strip_additional_properties):
    if isinstance(node, list):
        return [
            _normalize_schema_node(item, defs, seen, strip_additional_properties)
            for item in node
        ]
    if not isinstance(node, dict):
        return node

    ref = node.get("$ref")
    if isinstance(ref, str) and ref in defs:
        if ref in seen:
            return {"type": "object"}
        target = defs[ref]
        merged = {**target, **{k: v for k, v in node.items() if k != "$ref"}}
        return _normalize_schema_node(
            merged, defs, seen | {ref}, strip_additional_properties
        )

    drop_keys = {"$defs", "definitions", "$schema"}
    if strip_additional_properties:
        drop_keys.add("additionalProperties")

    out = {}
    for key, value in node.items():
        if key in drop_keys:
            continue
        if key == "properties" and isinstance(value, dict):
            out[key] = {
                prop: _normalize_schema_node(
                    schema, defs, seen, strip_additional_properties
                )
                for prop, schema in value.items()
            }
        else:
            out[key] = _normalize_schema_node(
                value, defs, seen, strip_additional_properties
            )
    return _unwrap_nullable_union(out)


def normalize_tool_schemas(tools, provider_id=None):
    """Inline $defs/$ref, unwrap nullable anyOf/oneOf, and strip strict-incompatible keys."""
    if not isinstance(tools, list):
        return tools
    strip_additional = provider_id == "google"
    normalized = []
    for tool in tools:
        if not isinstance(tool, dict):
            normalized.append(tool)
            continue
        func = tool.get("function")
        if isinstance(func, dict) and isinstance(func.get("parameters"), dict):
            params = func["parameters"]
            defs = _extract_schema_defs(params)
            clean_params = _normalize_schema_node(
                params, defs, frozenset(), strip_additional
            )
            normalized.append(
                {**tool, "function": {**func, "parameters": clean_params}}
            )
        elif isinstance(tool.get("parameters"), dict):
            params = tool["parameters"]
            defs = _extract_schema_defs(params)
            clean_params = _normalize_schema_node(
                params, defs, frozenset(), strip_additional
            )
            normalized.append({**tool, "parameters": clean_params})
        else:
            normalized.append(tool)
    return normalized


def is_free_attempt(provider, model):
    return (
        provider["id"] != "openai"
        and model["free"]
        and model["input_price"] == 0
        and model["output_price"] == 0
    )


def route_cost_bound(body, provider, model):
    if is_free_attempt(provider, model):
        return 0.0
    payload = {**body, "model": model["id"]}
    for field in ("provider_models", "provider_reasoning_effort", "routing_decision"):
        payload.pop(field, None)
    if payload.get("tools"):
        payload["tools"] = normalize_tool_schemas(payload["tools"], provider["id"])
    return cost_upper_bound(payload, model).get("cost_upper_bound_usd")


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
        try:
            self.session_cap = float(os.environ.get("TWT_SESSION_CAP_USD", "1"))
            if not 0 <= self.session_cap < float("inf"):
                raise ValueError
        except ValueError:
            raise ValueError(
                "TWT_SESSION_CAP_USD must be a finite nonnegative number"
            ) from None
        self.store = store
        self.client = client
        self.providers = (
            configuration if configuration is not None else configured_providers()
        )
        self.provider_names = provider_names() | {p["id"] for p in self.providers}
        self.clock = clock
        self.epoch_offset = time.time() - clock()
        self.calls = defaultdict(deque)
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
        self.store.cool_model(*key, self.cooldown_time() + ttl, reason, wait)

    def cooldown_time(self):
        return self.epoch_offset + self.clock()

    def credit_covered(self, provider, model, bound, cache=None):
        """True when a fresh credit offer can pay this attempt's bound.

        Conservative: an unbounded attempt, a stale or expired offer, a
        model the offer does not cover, or a remaining balance below the
        bound all mean no credit. `cache` memoizes per-provider offer and
        remaining lookups for one selection pass.
        """
        if bound is None:
            return False
        provider_id = provider["id"]
        if cache is None:
            cache = {}
        if provider_id not in cache:
            offer = self.store.credit_offer(provider_id)
            remaining = self.store.credit_remaining(provider_id) if offer else None
            cache[provider_id] = (offer, remaining)
        offer, remaining = cache[provider_id]
        if offer is None or remaining is None or bound > remaining:
            return False
        return offer["models"] is None or model["id"] in offer["models"]

    def select_strong(self, catalog, body, privacy, max_cost, budget):
        size = estimate_request_tokens(body)
        disabled = disabled_providers()
        paid_block = None
        ceiling_blocked = False
        retry_at = []
        current = self.cooldown_time()
        best = None
        best_rank = None
        task = body.get("routing_decision")
        factory_task = task in FACTORY_TASKS
        outcomes = self.store.task_outcomes(task) if factory_task else {}
        committed = self.store.daily_committed(now()[:10]) if budget is not None else 0
        credit_cache = {}
        for provider_order, provider in enumerate(self.providers):
            provider_id = provider["id"]
            if (
                provider_id in disabled
                or (
                    provider_id == "openai"
                    and (max_cost is None or self.store.openai_spend_today()["blocked"])
                )
                or missing(provider)
                or (
                    privacy == "strict"
                    and (
                        not provider["strict"]
                        or provider["trains_on_free_tier"] is not False
                    )
                )
            ):
                continue
            provider_cooldown = self.store.provider_cooldown(provider_id, current)
            for model in eligible_models(catalog, provider, body):
                free = is_free_attempt(provider, model)
                if factory_task:
                    # Eligibility is attempt data, never provider identity:
                    # a verified free attempt, or a paid attempt whose prices
                    # are finite and bounded by the budget/ceiling checks below.
                    prices = (model["input_price"], model["output_price"])
                    paid_priced = all(
                        p is not None and math.isfinite(p) and p >= 0 for p in prices
                    ) and any(p > 0 for p in prices)
                    if not free and not paid_priced:
                        continue
                key = (provider_id, model["id"])
                tpm = model.get("tpm")
                if tpm is not None and size > tpm:
                    continue
                model_cooldown = self.store.model_cooldown(*key, current)
                recent = [
                    call for call in self.calls.get(key, ()) if call > self.clock() - 60
                ]
                rpm = model.get("rpm")
                if rpm == 0:
                    continue
                blocked_until = max(
                    provider_cooldown["retry_at"] if provider_cooldown else 0,
                    model_cooldown["retry_at"] if model_cooldown else 0,
                    self.epoch_offset + recent[-rpm] + 60
                    if rpm and len(recent) >= rpm
                    else 0,
                )
                if blocked_until:
                    retry_at.append(blocked_until)
                    continue
                bound = 0.0 if free else route_cost_bound(body, provider, model)
                if (
                    not free
                    and budget is not None
                    and (bound is None or math.fsum((committed, bound)) > budget)
                ):
                    paid_block = (
                        "daily cap reached or paid attempt cost cannot be bounded"
                    )
                    continue
                if (
                    not free
                    and max_cost is not None
                    and (bound is None or bound > max_cost)
                ):
                    ceiling_blocked = True
                    continue
                price, input_price, model_id = model_rank(model)
                # A credit-covered attempt costs the caller nothing, so it
                # ranks ahead of any uncovered one; caps above still use the
                # nominal bound, so credit never widens a hard limit.
                covered = (
                    0
                    if not free
                    and self.credit_covered(provider, model, bound, credit_cache)
                    else 1
                )
                if factory_task:
                    successes, count = outcomes.get(key, (0, 0))
                    efficacy = (successes + 1) / (count + 2)
                    rank = (
                        covered,
                        float("inf") if bound is None else bound / efficacy,
                        -efficacy,
                        price,
                        input_price,
                        model_id,
                    )
                else:
                    rank = (covered, price, input_price, model_id)
                if best_rank is None or rank < best_rank:
                    best, best_rank = (provider, model), rank
        return best, paid_block, ceiling_blocked, min(retry_at, default=None)

    def model_block(self, provider, model, size, *, skip_wait=False):
        """Return (reason, hard) when per-model state rules the model out, else None.

        Read-only. Rate waits (RPM, Retry-After, transport) stay with reserve().
        """
        key = (provider["id"], model["id"])
        limit = model.get("tpm")
        if limit is not None and size > limit:
            return (
                f"request too large: ~{size} tokens exceeds {limit} TPM limit",
                False,
            )
        entry = self.store.model_cooldown(*key, self.cooldown_time())
        if entry is not None and (skip_wait or not entry[2]):
            return entry[1], True
        return None

    async def reserve(self, model, key, remaining, *, defer_retry_after=False):
        waited = 0
        while True:
            async with self.lock:
                current = self.clock()
                entry = self.store.model_cooldown(*key, self.cooldown_time())
                if entry is not None and not entry[2]:
                    return entry[1], waited, None
                wait_until, wait_reason = 0, "Retry-After cooldown"
                if entry is not None and entry[2]:
                    # Only a 429 entry ("Retry-After cooldown") may skip
                    # the wait on a routed request; a transport entry
                    # still sleeps it out, as before.
                    if defer_retry_after and entry[1] == "Retry-After cooldown":
                        return entry[1], waited, None
                    wait_until, wait_reason = entry[0] - self.epoch_offset, entry[1]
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
            )
        except BaseException:
            if not dispatch["started"]:
                self.store.release_trace(trace_id)
            raise

    def session_cap_error(self):
        return {
            "error": {
                "message": f"TwT session spend cap (${self.session_cap:g}) reached or the next attempt cannot fit within the remaining budget.",
                "type": "session_cap_reached",
            }
        }

    async def _complete(
        self,
        body,
        privacy,
        session,
        trace_id,
        disconnected,
        dispatch,
        max_cost,
    ):
        started = self.clock()
        original_body = dict(body)
        body = nonstreaming_body(body)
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
        if session and self.store.session_spend(session) >= self.session_cap:
            trace["http_status"] = 402
            return self.finish_trace(trace, self.session_cap_error(), started, None)
        catalog = catalog_models(self.store, self.providers)
        requested = trace["route"]
        if requested not in ROUTE_TIERS:
            catalog = resolve_model(catalog, requested, self.provider_names)
        absent = set()
        response_payload = None
        context = None
        try:
            budget = daily_budget()
        except ValueError:
            trace["response"] = {
                "error": {
                    "message": "TWT_DAILY_BUDGET_USD must be a finite nonnegative number"
                }
            }
            trace["http_status"] = 500
            self.store.save_trace(trace)
            return trace["response"], 500, trace_headers(trace)
        strong = body.get("model") in ("route:strong", "route:coding")
        retry_at = None
        ceiling_blocked = False
        if strong:
            choice, paid_block, ceiling_blocked, retry_at = self.select_strong(
                catalog, body, privacy, max_cost, budget
            )
            pending = deque([choice] if choice else [])
            if not choice and paid_block:
                response_payload = {
                    "error": {"message": paid_block, "type": "daily_cap_reached"}
                }
                trace["http_status"] = 402
        else:
            credit_cache = {}

            def credit_covered(provider, model):
                bound = route_cost_bound(body, provider, model)
                return bound not in (None, 0.0) and self.credit_covered(
                    provider, model, bound, credit_cache
                )

            pending = deque(
                (provider, None)
                for provider in order_providers(
                    self.providers, catalog, body, privacy, covered=credit_covered
                )
            )
        rate_limited = False
        hard_failure = False
        names_models = set()
        waited = 0
        attempted_by_provider = defaultdict(set)
        session_blocked = False
        while pending:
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
            provider, candidate = pending.popleft()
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
            if not strong:
                trace["attempts"].append(attempt)
            if blocked_provider := self.store.provider_cooldown(
                provider["id"], self.cooldown_time()
            ):
                attempt["reason"] = f"provider cooldown: {blocked_provider['reason']}"
                continue
            if provider["id"] in disabled_providers():
                attempt["reason"] = "disabled by account policy"
                continue
            if provider["id"] == "openai" and max_cost is None:
                attempt["reason"] = "OpenAI requires a request cost ceiling"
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
            candidates = (
                [candidate] if strong else eligible_models(catalog, provider, body)
            )
            if not candidates:
                attempt["reason"] = (
                    "no synced eligible chat model matching requested model/free-tier/tools/JSON capabilities; run twt sync"
                )
                continue
            size = estimate_request_tokens(body)
            ranked = candidates if strong else sorted(candidates, key=model_rank)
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
            attempted = attempted_by_provider[provider["id"]]
            blocked = []
            model = None
            for candidate in ranked:
                if candidate["id"] in attempted:
                    continue
                block = self.model_block(provider, candidate, size)
                if (
                    candidate.get("context_length")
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
                    attempt["reason"] = "no eligible model"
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
            attempted.add(model["id"])
            if (
                not strong
                and len(attempted) < CANDIDATE_ATTEMPTS_PER_PROVIDER
                and any(candidate["id"] not in attempted for candidate in ranked)
            ):
                pending.append((provider, None))
            reason, delay, reservation = await self.reserve(
                model,
                key,
                0 if strong else self.free_wait_seconds - waited,
                defer_retry_after=True,
            )
            waited += delay
            if reason:
                attempt["reason"] = reason
                if reason == "Retry-After cooldown":
                    rate_limited = True
                elif reason != "local RPM limit":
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
            free_model = is_free_attempt(provider, model)
            daily_cap = None if free_model else budget
            attempt["request"] = {**body, "model": model["id"]}
            if google_history is not None:
                attempt["request"]["messages"] = google_history
            attempt["request"].pop("provider_models", None)
            attempt["request"].pop("provider_reasoning_effort", None)
            attempt["request"].pop("routing_decision", None)
            if attempt["request"].get("tools"):
                attempt["request"]["tools"] = normalize_tool_schemas(
                    attempt["request"]["tools"], provider["id"]
                )
            if provider["id"] == "cloudflare":
                attempt["request"]["messages"], dropped = cloudflare_messages(
                    attempt["request"].get("messages")
                )
                if dropped:
                    attempt["content_conversion"] = {
                        "dropped_parts": dropped,
                        "reason": "Workers AI accepts only string content; non-text parts left out",
                    }
            is_openai = provider["id"] == "openai"
            bound_details = {}
            if not free_model and (
                session or max_cost is not None or daily_cap is not None
            ):
                bound_details = cost_upper_bound(attempt["request"], model)
            bound = bound_details.get("cost_upper_bound_usd")
            if max_cost is not None and (is_openai or not free_model):
                # Request cost ceiling (X-Max-Cost-Usd): this attempt's worst case plus every
                # earlier called attempt's actual or reserved cost must fit, or it is never sent.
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
                    ceiling_blocked = True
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
            if not free_model:
                # Hold this attempt's bound against any fresh credit offer
                # before dispatch, so concurrent traces cannot spend the
                # same balance twice. A failed hold is not an error: the
                # attempt proceeds as a normal paid attempt.
                credit_bound = (
                    bound
                    if bound is not None
                    else route_cost_bound(attempt["request"], provider, model)
                )
                if (
                    credit_bound is not None
                    and self.credit_covered(provider, model, credit_bound)
                    and self.store.reserve_credit(
                        trace_id, provider["id"], credit_bound
                    )
                ):
                    attempt["credit"] = True
            if is_openai or session or daily_cap is not None:
                daily_day = now()[:10] if daily_cap is not None else None
                blocked, openai_day = self.store.reserve_attempt(
                    trace_id,
                    0.0 if free_model else bound,
                    session=session,
                    session_cap=self.session_cap,
                    openai=is_openai,
                    daily_cap=daily_cap,
                    daily_day=daily_day,
                )
                if blocked:
                    session_blocked |= blocked == "session"
                    attempt["reason"] = {
                        "daily": "daily budget: worst case cannot fit within the remaining budget",
                        "session": "session spend cap: worst case cannot fit within the remaining budget",
                        "openai": "OpenAI daily spend tripwire: worst case exceeds remaining daily budget",
                    }[blocked]
                    attempt["request"] = None
                    async with self.lock:
                        window = self.calls[key]
                        if reservation in window:
                            window.remove(reservation)
                    if blocked == "daily" and strong:
                        response_payload = {
                            "error": {
                                "message": attempt["reason"],
                                "type": "daily_cap_reached",
                            }
                        }
                        trace["http_status"] = 402
                        break
                    continue
                if daily_day is not None:
                    attempt["daily_day"] = daily_day
                if openai_day is not None:
                    attempt["openai_day"] = openai_day
            attempt["called"] = True
            if strong:
                trace["attempts"].append(attempt)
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
                    prompt = attempt["prompt_tokens"]
                    completion = attempt["completion_tokens"]
                    attempt["cost_usd"] = (
                        openai_usage_cost(payload, model, prompt, completion)
                        if provider["id"] == "openai"
                        else prompt * model["input_price"]
                        + completion * model["output_price"]
                    )
                cooldown = max(
                    MIN_FAILURE_COOLDOWN_SECONDS,
                    retry_seconds(response.headers.get("Retry-After")),
                )
                if response.status_code == 429:
                    cooldown = quota_retry_seconds(
                        response, payload, self.cooldown_time()
                    )
                    current = self.cooldown_time()
                    cooldown = (
                        self.store.record_model_failure(
                            *key, current, cooldown, "Retry-After cooldown", wait=True
                        )
                        - current
                    )
                    rate_limited = True
                if 500 <= response.status_code < 600:
                    self.cool(
                        key,
                        cooldown,
                        "overload cooldown",
                        False,
                    )
                if response.status_code in MODEL_UNAVAILABLE_STATUSES:
                    self.store.retire_model(*key)
                if response.status_code in MODEL_REFUSAL_STATUSES:
                    self.store.record_model_failure(
                        *key,
                        self.cooldown_time(),
                        MODEL_UNAVAILABLE_COOLDOWN_SECONDS,
                        "model unavailable cooldown",
                    )
                if response.status_code == 400:
                    self.store.record_model_failure(
                        *key, self.cooldown_time(), cooldown, "HTTP 400 cooldown"
                    )
                if response.status_code >= 400:
                    attempt["reason"] = request_error_reason(
                        provider["id"], response.status_code, payload
                    )
                    settle_refusal(attempt)
                    if reason := provider_rejection(response.status_code, payload):
                        current = self.cooldown_time()
                        self.store.cool_provider(
                            provider["id"],
                            current,
                            provider_retry_at(response, payload, current),
                            reason,
                        )
                        attempt["reason"] = f"provider cooldown: {reason}"
                    if response.status_code == 429:
                        attempt["reason"] += f"; cooldown {round(cooldown)}s"
                    if response.status_code in (400, 422):
                        if body.get("model", "default") not in ROUTE_TIERS:
                            response_payload = payload
                            trace["http_status"] = response.status_code
                        break
                    continue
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
                    if strong:
                        self.cool(key, cooldown, "invalid response cooldown", False)
                    continue
                # Strip thought-block leaks from the live payload before
                # judging it: Gemma-style models emit literal
                # <thought>...</thought> text with no tool calls, which is
                # unusable to a coding agent. Stripped thought-only turns
                # stop in the empty branch below.
                for completion_choice in payload["choices"]:
                    message = completion_choice.get("message")
                    if not isinstance(message, dict):
                        continue
                    cleaned = strip_leaked_thoughts(message.get("content"))
                    if cleaned is not message.get("content"):
                        completion_choice["message"] = {**message, "content": cleaned}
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
                    if all(c.get("finish_reason") == "length" for c in empty):
                        attempt["reason"] += (
                            " (finish_reason length: the output token budget ran out"
                            " before any visible output; raise max_tokens or lower"
                            " reasoning effort)"
                        )
                    elif strong:
                        self.cool(key, cooldown, "empty response cooldown", False)
                    continue
                if unoffered_tool_names(body, payload):
                    self.store.record_model_failure(
                        *key, self.cooldown_time(), 0, "unoffered tool cooldown"
                    )
                    attempt["reason"] = (
                        "upstream HTTP 200: model called a tool not in request.tools"
                    )
                    continue
                normalize_tool_arguments(payload)
                bound_tool_calls(payload)
                attempt["reason"] = "success"
                self.store.reset_model_failures(*key)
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
                if isinstance(error, (httpx.ConnectError, httpx.ConnectTimeout)):
                    current = self.cooldown_time()
                    self.store.cool_provider(
                        provider["id"], current, current + 300, attempt["reason"]
                    )
                else:
                    self.cool(key, 300, "transport failure cooldown", True)
            finally:
                if attempt["http_status"] != 429:
                    hard_failure = True
                attempt["latency_ms"] = (self.clock() - request_start) * 1000
                if (is_openai or session) and attempt["cost_usd"] is None:
                    attempt.update(bound_details)
                if (
                    is_openai or not model["free"] or (session and not free_model)
                ) and attempt["cost_usd"] is None:
                    attempt.update(cost_upper_bound(attempt["request"], model, attempt))
        if response_payload is None and session_blocked:
            response_payload = self.session_cap_error()
            trace["http_status"] = 402
        if response_payload is None:
            reasons = "; ".join(
                f"{a['provider']} ({a['model']}): {a['reason']}"
                if a["model"] and id(a) not in names_models
                else f"{a['provider']}: {a['reason']}"
                for a in trace["attempts"]
            )
            message = "No provider available. " + (
                reasons
                or (
                    "Request cost ceiling excludes all otherwise eligible models."
                    if ceiling_blocked
                    else "No healthy catalog model meets the request constraints."
                )
            )
            if absent:
                message += ". Missing environment variables: " + ", ".join(
                    sorted(absent)
                )
            response_payload = {
                "error": {"message": message, "type": "no_provider_available"}
            }
            if strong and choice is not None:
                provider, model = choice
                current = self.cooldown_time()
                cooldown = self.store.model_cooldown(
                    provider["id"], model["id"], current
                )
                provider_cooldown = self.store.provider_cooldown(
                    provider["id"], current
                )
                retry_at = (
                    max(
                        cooldown["retry_at"] if cooldown else 0,
                        provider_cooldown["retry_at"] if provider_cooldown else 0,
                    )
                    or retry_at
                )
            if retry_at is not None:
                response_payload["error"]["retry_at"] = retry_at
            response_payload["error"]["rate_limited_only"] = (
                rate_limited and not hard_failure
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
        return self.finish_trace(trace, response_payload, started, context)

    def finish_trace(self, trace, response_payload, started, context):
        trace["response"] = response_payload
        called = settle_trace_cost(trace)
        credit_attempt = next((a for a in called if a.get("credit")), None)
        if credit_attempt is not None:
            trace["credit_provider"] = credit_attempt["provider"]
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
        trace["latency_ms"] = (self.clock() - started) * 1000
        trace["flags"] = flags_for(self.store, trace, context)
        self.store.save_trace(trace)
        self.cancelled.discard(trace["trace_id"])
        return response_payload, trace["http_status"], trace_headers(trace)


def create_app(store=None, client=None, configuration=None):
    storage = store or Store()
    # An injected client or provider list means the caller owns the catalog.
    owns_catalog = client is None and configuration is None
    configuration = configured_providers() if configuration is None else configuration
    http = client or httpx.AsyncClient(
        timeout=float(os.environ.get("TWT_UPSTREAM_TIMEOUT_SECONDS", "120")),
        trust_env=not any("local_model" in p for p in configuration),
    )
    gateway = Gateway(storage, http, configuration)

    @asynccontextmanager
    async def lifespan(app):
        refresh = (
            asyncio.create_task(refresh_catalog(storage)) if owns_catalog else None
        )
        yield
        if refresh:
            refresh.cancel()
            await asyncio.gather(refresh, return_exceptions=True)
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
            "features": [
                "request_cost_ceiling",
                "task_routing",
                "coding_cost_quote",
                "factory_task_routing",
                "factory_task_outcomes",
            ],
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

    @app.get("/v1/spend/openai")
    async def openai_spend():
        return storage.openai_spend_today(split=True)

    @app.post("/v1/chat/completions/quote")
    async def quote(request: Request):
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
            max_cost = float(request.headers.get("X-Max-Cost-Usd", "nan"))
        except ValueError:
            return error_response("Invalid JSON or request cost ceiling", 400)
        if not 0 <= max_cost < float("inf"):
            return error_response("Expected a finite nonnegative cost ceiling", 400)
        if (
            not isinstance(body, dict)
            or body.get("model") != "route:coding"
            or not isinstance(body.get("messages"), list)
            or not body["messages"]
        ):
            return error_response("Expected route:coding and nonempty messages", 400)
        try:
            budget = daily_budget()
        except ValueError:
            return error_response("Invalid TWT_DAILY_BUDGET_USD", 500)
        body = nonstreaming_body(body)
        choice, paid_block, ceiling_blocked, _ = gateway.select_strong(
            catalog_models(storage, gateway.providers),
            body,
            request.headers.get("X-Privacy", "standard").lower(),
            max_cost,
            budget,
        )
        if choice:
            bound = route_cost_bound(body, *choice)
            if bound is not None and gateway.credit_covered(
                choice[0], choice[1], bound
            ):
                # Quote the same effective cost dispatch will use: a
                # credit-covered attempt costs the caller nothing.
                bound = 0.0
            if bound is not None and bound <= max_cost:
                return {"fits": True, "cost_upper_bound_usd": bound}
            return {"fits": False}
        if ceiling_blocked and not paid_block:
            return {"fits": False}
        return error_response(paid_block or "No eligible coding model to quote", 503)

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
            body["routing_decision"] = request.headers["X-Routing-Decision"]
        payload, status, response_headers = await gateway.complete(
            body,
            privacy,
            request.headers.get("X-Session-Id"),
            trace_id,
            request.is_disconnected,
            max_cost,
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
            result.append(receipt_for_trace(trace))
        return {"receipts": result}

    @app.post("/v1/receipts/task-outcome")
    async def task_outcome(request: Request):
        origin = request.headers.get("origin")
        if origin is not None and not loopback_origin(origin):
            return error_response("Only loopback origins are allowed", 403)
        try:
            body = await request.json()
            trace_id = str(uuid.UUID(body["trace_id"]))
            success = body["success"]
            if type(success) is not bool:
                raise ValueError
        except (ValueError, TypeError, KeyError, AttributeError):
            return error_response("Expected UUID trace_id and boolean success", 400)
        trace = storage.trace(trace_id)
        session = request.headers.get("X-Session-Id")
        if (
            not trace
            or not session
            or trace["session_id"] != session
            or trace.get("routing_decision") not in FACTORY_TASKS
            or trace["http_status"] != 200
        ):
            return error_response(
                "No matching successful factory dispatch receipt", 404
            )
        if not storage.record_task_outcome(trace, success):
            return error_response(
                "Task outcome already recorded with a different value", 409
            )
        return receipt_for_trace(storage.trace(trace_id))

    @app.get("/v1/credits")
    async def credits(request: Request):
        origin = request.headers.get("origin")
        if origin is not None and not loopback_origin(origin):
            return error_response("Only loopback origins are allowed", 403)
        result = {
            "credits": [
                {
                    "provider": offer["provider"],
                    "source": offer["source"],
                    "remaining": offer["remaining"],
                    "unit": offer["unit"],
                    "expires_at": offer["expires_at"],
                    "verified_at": offer["verified_at"],
                }
                for offer in storage.credit_offers()
            ]
        }
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.get("/v1/observability")
    async def observability(
        request: Request,
        since: datetime,
        until: datetime,
        limit: int = Query(20, ge=1, le=100),
    ):
        origin = request.headers.get("origin")
        if origin is not None and not loopback_origin(origin):
            return error_response("Only loopback origins are allowed", 403)
        if since.utcoffset() is None or until.utcoffset() is None or since >= until:
            return error_response(
                "Expected timezone-aware timestamps with since before until", 400
            )
        result = window_report(
            storage,
            since.astimezone(UTC).isoformat(),
            until.astimezone(UTC).isoformat(),
            limit,
        )
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    return app
