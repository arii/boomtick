import asyncio
import json
import logging
import os
import re
from datetime import UTC, datetime
from importlib.resources import files

import httpx

# Catalog rows are selectable only while the sync that produced them is this
# fresh. The gateway syncs itself at startup and well inside this window
# (refresh_catalog). If every retry fails, the lapsed sync must surface as an
# empty catalog (with the gateway's "run twt sync" error) instead of silently
# serving stale model IDs and prices.
CATALOG_FRESH_SECONDS = 24 * 3600
CATALOG_REFRESH_SECONDS = 12 * 3600
CATALOG_RETRY_SECONDS = 3600

logger = logging.getLogger("uvicorn.error")

LITELLM_SHA = "8054a3cd277ab6e1ae2a9ffa8fe4071a19a8ff65"
PRICE_URL = f"https://raw.githubusercontent.com/BerriAI/litellm/{LITELLM_SHA}/model_prices_and_context_window.json"
OPENROUTER_URL = "https://openrouter.ai/api/v1/models"
OLLAMA_URL = "http://127.0.0.1:11434"


PARAMETERS_BILLIONS = re.compile(r"(?:^|[-_])(\d+(?:\.\d+)?)b(?:$|[-_:])")
WEAK_VARIANTS = {
    "lite",
    "nano",
    "micro",
    "mini",
    "tiny",
    "small",
    "guard",
    "safeguard",
    "embedding",
    "router",
    "distill",
}
FAST_VARIANTS = {"flash", "lightning", "turbo", "fast"}
CODING_VARIANTS = {"code", "coder", "coding"}
FLAGSHIP_VARIANTS = {"pro", "ultra", "max", "super"}


def capability_tier(model):
    context = model.get("context_length") or 0
    if (
        not model["tools"]
        or context < 32_768
        or model["input_price"] is None
        or model["output_price"] is None
    ):
        return None
    name = model["id"].casefold().rsplit("/", 1)[-1].removesuffix(":free")
    variants = set(re.findall(r"[a-z]+", name))
    size = PARAMETERS_BILLIONS.search(name)
    size = float(size[1]) if size else None
    if variants & WEAK_VARIANTS or (size is not None and size < 8):
        return None
    reasoning = model.get("reasoning")
    if context >= 196_608 and (
        variants & CODING_VARIANTS
        or (reasoning and variants & FLAGSHIP_VARIANTS and not variants & FAST_VARIANTS)
    ):
        return "coding"
    if (variants & FAST_VARIANTS and reasoning) or (
        size is not None and 8 <= size <= 32
    ):
        return "fast"
    if context >= 65_536 and (reasoning or (size is not None and size >= 70)):
        return "strong"
    return None


def _all_providers():
    return json.loads(files("twt").joinpath("providers.json").read_text())["providers"]


def provider_names():
    return {p["id"] for p in _all_providers()}


def resolve_model(catalog, requested, provider_names):
    provider, separator, model_id = requested.partition("/")
    if separator and provider in provider_names:
        return [m for m in catalog if m["provider"] == provider and m["id"] == model_id]
    return [m for m in catalog if m["id"] == requested]


def _provider_ids(name):
    ids = {
        item.strip().lower()
        for item in os.environ.get(name, "").split(",")
        if item.strip()
    }
    unknown = ids - provider_names()
    if unknown:
        raise ValueError(f"Unknown {name}: " + ", ".join(sorted(unknown)))
    return ids


def providers():
    """Hosted providers. `default_disabled` ones need TWT_ENABLED_PROVIDERS."""
    enabled = _provider_ids("TWT_ENABLED_PROVIDERS")
    return [
        p
        for p in _all_providers()
        if not p.get("default_disabled") or p["id"] in enabled
    ]


def disabled_providers():
    """Explicit account exclusions override credentials and cached catalog rows."""
    return _provider_ids("TWT_DISABLED_PROVIDERS")


def configured_providers():
    model = os.environ.get("TWT_OLLAMA_MODEL")
    if model:
        return [
            {
                "id": "ollama",
                "base_url": f"{OLLAMA_URL}/v1",
                "local_model": model,
                "strict": True,
                "trains_on_free_tier": False,
            }
        ]
    return providers()


def _fresh(synced_at, current):
    """A catalog row is current only with a sync stamp inside the window."""
    stamped = None
    if isinstance(synced_at, str):
        try:
            stamped = datetime.fromisoformat(synced_at)
        except ValueError:
            stamped = None  # an unparseable stamp is not a fresh stamp
    return (
        stamped is not None
        and 0 <= (current - stamped).total_seconds() <= CATALOG_FRESH_SECONDS
    )


def _selectable(model, current):
    # Checked-in rows for discovery-blocked providers are stored for
    # visibility but are never selectable: no live listing vouches for them.
    return model.get("listed") is not False and _fresh(model.get("synced_at"), current)


def catalog_models(store, configuration):
    # Cached rows of a default-off provider stay hidden once it is no longer enabled.
    enabled = {p["id"] for p in providers()}
    disabled = disabled_providers() | {
        p["id"] for p in _all_providers() if p["id"] not in enabled
    }
    current = datetime.now(UTC)
    local_model = next(
        (p["local_model"] for p in configuration if "local_model" in p), None
    )
    if local_model:
        return [
            m
            for m in store.models()
            if m["provider"] == "ollama"
            and m["id"] == local_model
            and _selectable(m, current)
        ]
    free_providers = {p["id"] for p in configuration if p.get("free_prototyping")}
    return [
        {**m, "free": True, "input_price": 0.0, "output_price": 0.0}
        if m["free"] or m["provider"] in free_providers
        else m
        for m in store.models()
        if m["provider"] != "ollama"
        and _selectable(m, current)
        and m["provider"] not in disabled
        and (
            m["provider"] != "openai"
            or (
                not m["free"]
                and (m["input_price"] or 0) > 0
                and (m["output_price"] or 0) > 0
                and any(p["id"] == "openai" and not missing(p) for p in configuration)
            )
        )
    ]


def missing(provider):
    keys = [provider["key_env"]] if "key_env" in provider else []
    return [
        key
        for key in [*keys, *provider.get("required_env", [])]
        if not os.environ.get(key)
    ]


def base_url(provider):
    return provider["base_url"].replace(
        "{account_id}", os.environ.get("CLOUDFLARE_ACCOUNT_ID", "")
    )


def headers(provider):
    if "key_env" not in provider:
        return {}
    return {"Authorization": f"Bearer {os.environ[provider['key_env']]}"}


def number(value):
    try:
        result = float(value)
        return result if result >= 0 and result < float("inf") else None
    except (TypeError, ValueError):
        return None


def output_cap(provider, row, metadata, reference, prices):
    known = provider.get("models", {}).get(row["id"], {})
    selected = [
        known.get("max_output_tokens"),
        row.get("max_output_tokens"),
        metadata.get("max_output_tokens"),
    ]
    router_cap = (reference.get("top_provider") or {}).get("max_completion_tokens")
    if provider["id"] == "openrouter":
        selected.append(router_cap)
    selected = [value for value in selected if type(value) is int and value > 0]
    if selected:
        return max(selected)
    alternatives = [router_cap]
    for key, info in prices.items():
        if key == row["id"] or key.partition("/")[2] == row["id"]:
            alternatives.append(info.get("max_output_tokens"))
    return max(
        (value for value in alternatives if type(value) is int and value > 0),
        default=None,
    )


def normalize(provider, row, prices, router, listed=True):
    model_id = row["id"]
    lookup_id = (
        model_id.removeprefix("models/") if provider["id"] == "google" else model_id
    )
    prefix = provider["map_prefix"]
    metadata = prices.get(f"{prefix}/{lookup_id}", {})
    if not metadata:
        candidate = prices.get(lookup_id, {})
        if candidate.get("litellm_provider") == prefix:
            metadata = candidate
    # Cross-reference exact IDs only: suffix matching can attach another model's capabilities.
    provider_lists_metadata = provider["id"] in {"openrouter", "amd-tokenlab"}
    reference = row if provider_lists_metadata else router.get(lookup_id, {})
    params = reference.get("supported_parameters", [])
    mode = metadata.get("mode")
    architecture = reference.get("architecture", {})
    outputs = architecture.get("output_modalities", [])
    known = provider.get("models", {}).get(model_id, {})
    pricing = row.get("pricing", {}) if provider["id"] == "openrouter" else {}
    input_price = number(pricing.get("prompt"))
    output_price = number(pricing.get("completion"))
    if input_price is None:
        input_price = number(metadata.get("input_cost_per_token"))
    if output_price is None:
        output_price = number(metadata.get("output_cost_per_token"))
    free = known.get("free", False) or (
        provider["id"] == "openrouter"
        and number(pricing.get("prompt")) == 0
        and number(pricing.get("completion")) == 0
    )
    if provider.get("free_prototyping"):
        free = True
    chat = (
        False
        if model_id.endswith(":batch")
        else known.get("chat", "text" in outputs if outputs else mode == "chat")
    )
    if "supported_parameters" in reference:
        tools = known.get("tools", "tools" in params)
        json_mode = known.get("json", "response_format" in params)
        json_schema = known.get("json_schema", "structured_outputs" in params)
    else:
        tools = known.get("tools", metadata.get("supports_function_calling") is True)
        json_mode = known.get("json", metadata.get("supports_response_schema") is True)
        json_schema = known.get(
            "json_schema", metadata.get("supports_response_schema") is True
        )
    default_rpm = provider.get("rpm")
    if provider["id"] == "openrouter" and not model_id.endswith(":free"):
        default_rpm = None
    rpm = known.get("rpm", default_rpm)
    context_length = (
        known.get("context_length")
        or reference.get("context_length")
        or metadata.get("max_input_tokens")
    )
    return {
        "provider": provider["id"],
        "id": model_id,
        "chat": chat,
        "tools": tools,
        "reasoning": metadata.get("supports_reasoning") is True
        or "reasoning" in params,
        "json": json_mode,
        "json_schema": json_schema,
        "context_length": context_length,
        "max_output_tokens": output_cap(provider, row, metadata, reference, prices),
        "input_price": 0.0 if free else input_price,
        "output_price": 0.0 if free else output_price,
        **(
            {"cached_input_price": number(metadata.get("cache_read_input_token_cost"))}
            if provider["id"] == "openai"
            else {}
        ),
        "free": free,
        "rpm": rpm,
        "daily": known.get("daily"),
        "tpm": known.get("tpm"),
        "listed": listed,
        "synced_source": (
            provider.get("models_url") or base_url(provider) + "/models"
            if listed
            else "checked-in providers.json (no live listing)"
        ),
        "metadata_source": (
            base_url(provider) + "/models"
            if provider["id"] == "amd-tokenlab"
            else OPENROUTER_URL
            if reference
            else PRICE_URL
        ),
        "price_source": (
            provider.get("verified", {}).get("pricing", {}).get("source")
            if free
            else None
        )
        or (OPENROUTER_URL if provider["id"] == "openrouter" else PRICE_URL),
    }


async def require_local_ollama(client):
    response = await client.get(f"{OLLAMA_URL}/api/status")
    response.raise_for_status()
    status = response.json()
    cloud = status.get("cloud") if isinstance(status, dict) else None
    if not isinstance(cloud, dict) or cloud.get("disabled") is not True:
        raise ValueError("Ollama cloud must be disabled (OLLAMA_NO_CLOUD=1)")


def ollama_model_name(model):
    name = model.casefold().removeprefix("registry.ollama.ai/")
    if name.count("/") == 1:
        name = name.removeprefix("library/")
    return name if ":" in name.rsplit("/", 1)[-1] else f"{name}:latest"


async def ollama_running_context(client, model):
    try:
        response = await client.get(f"{OLLAMA_URL}/api/ps", timeout=1)
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    rows = payload.get("models") if isinstance(payload, dict) else None
    name = ollama_model_name(model)
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not isinstance(row.get("model"), str):
            continue
        context = row.get("context_length")
        if (
            ollama_model_name(row["model"]) == name
            and type(context) is int
            and context > 0
        ):
            return context
    return None


async def sync_ollama(store, client, model):
    await require_local_ollama(client)
    source = f"{OLLAMA_URL}/api/show"
    response = await client.post(source, json={"model": model})
    response.raise_for_status()
    details = response.json()
    capabilities = details.get("capabilities") if isinstance(details, dict) else None
    if (
        not isinstance(capabilities, list)
        or "completion" not in capabilities
        or details.get("remote_model")
        or details.get("remote_host")
    ):
        raise ValueError(
            f"Ollama model {model!r} must be an installed local chat model"
        )
    info = details.get("model_info")
    architecture = info.get("general.architecture") if isinstance(info, dict) else None
    context = (
        info.get(f"{architecture}.context_length")
        if isinstance(architecture, str)
        else None
    )
    store.replace_models(
        "ollama",
        [
            {
                "provider": "ollama",
                "id": model,
                "chat": True,
                "tools": "tools" in capabilities,
                "json": False,
                "json_schema": False,
                "context_length": context
                if type(context) is int and context > 0
                else None,
                "input_price": 0.0,
                "output_price": 0.0,
                "free": True,
                "rpm": None,
                "daily": None,
                "listed": True,
                "synced_source": source,
                "metadata_source": source,
                "price_source": "local",
            }
        ],
    )
    return ["ollama: synced 1 model"]


async def sync(store, client=None, configuration=None):
    disabled = disabled_providers()
    configuration = configured_providers() if configuration is None else configuration
    local_model = next(
        (p["local_model"] for p in configuration if "local_model" in p), None
    )
    owned = client is None
    client = client or httpx.AsyncClient(
        timeout=60,
        follow_redirects=not local_model,
        trust_env=not local_model,
    )
    messages = []
    try:
        if local_model:
            return await sync_ollama(store, client, local_model)
        response = await client.get(PRICE_URL)
        response.raise_for_status()
        prices = response.json()
        response = await client.get(OPENROUTER_URL)
        response.raise_for_status()
        router_rows = response.json()["data"]
        router = {m["id"]: m for m in router_rows}
        messages.append(f"LiteLLM {LITELLM_SHA}: {len(prices)} entries")
        messages.append(f"OpenRouter public catalog: {len(router)} models (no key)")
        for provider in configuration:
            if provider["id"] in disabled:
                messages.append(f"{provider['id']}: DISABLED by account policy")
                continue
            absent = missing(provider)
            listed = True
            if provider["id"] == "openrouter":
                rows = router_rows
            elif absent and not provider.get("public_models"):
                messages.append(
                    f"{provider['id']}: SKIPPED missing {', '.join(absent)}"
                )
                continue
            elif provider.get("discovery_blocked"):
                if provider.get("models"):
                    listed = False
                    rows = [{"id": m} for m in provider["models"]]
                else:
                    messages.append(
                        f"{provider['id']}: BLOCKED {provider['discovery_blocked']}"
                    )
                    continue
            else:
                try:
                    response = await client.get(
                        provider.get("models_url") or base_url(provider) + "/models",
                        headers={} if absent else headers(provider),
                    )
                    response.raise_for_status()
                    rows = response.json()["data"]
                    if not isinstance(rows, list) or any(
                        not isinstance(r, dict) or not isinstance(r.get("id"), str)
                        for r in rows
                    ):
                        raise ValueError("Invalid model list")
                except (httpx.HTTPError, KeyError, ValueError):
                    messages.append(
                        f"{provider['id']}: FAILED model listing; cached rows retained "
                        "until their sync stamp ages out"
                    )
                    continue
            if listed and provider["id"] != "google":
                # Only a live provider listing can reinstate a model retired by HTTP 404/410.
                store.unretire_models(provider["id"], [row["id"] for row in rows])
            retired = store.retired_models(provider["id"])
            models = [
                normalize(provider, row, prices, router, listed=listed)
                for row in rows
                if row["id"] not in retired and not row["id"].endswith(":batch")
            ]
            store.replace_models(provider["id"], models)
            if listed:
                messages.append(f"{provider['id']}: synced {len(models)} models")
            else:
                messages.append(
                    f"{provider['id']}: UNVERIFIED checked-in model list "
                    f"(discovery blocked: {provider['discovery_blocked']}); "
                    f"{len(models)} models stored but not selectable"
                )
            if absent:
                messages.append(
                    f"{provider['id']}: inference SKIPPED missing {', '.join(absent)}"
                )
        return messages
    finally:
        if owned:
            await client.aclose()


async def refresh_catalog(store):
    """Sync now, then before the rows expire. A failed sync keeps the stored rows."""
    while True:
        try:
            messages = await sync(store)
            failed = [m for m in messages if ": FAILED " in m]
        except Exception as error:  # noqa: BLE001 - the loop must outlive any failure
            failed = [f"{type(error).__name__}: {error}"]
        if failed:
            logger.warning("Catalog sync failed, will retry: %s", "; ".join(failed))
        else:
            logger.info("Catalog synced")
        await asyncio.sleep(
            CATALOG_RETRY_SECONDS if failed else CATALOG_REFRESH_SECONDS
        )
