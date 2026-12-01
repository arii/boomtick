import asyncio
import json
from datetime import UTC, datetime

import httpx
import pytest
from test_gateway import reply, run, setup
from twt.gateway import (
    Gateway,
    create_app,
    eligible_models,
    google_quota_window,
    model_rank,
)


def test_strong_local_free_nebius_order_and_receipt(store, monkeypatch):
    config = setup(store, monkeypatch, 3)
    for provider, name, free in zip(
        config, ["nebius", "nvidia", "openrouter"], [False, True, True]
    ):
        old = provider["id"]
        provider["id"] = name
        provider["strong_model"] = f"{name}-strong"
        rows = store.models()
        model = next(m for m in rows if m["provider"] == old)
        model.update(
            provider=name,
            id=f"{name}-strong",
            free=free,
            input_price=0 if free else 0.001,
            output_price=0 if free else 0.002,
        )
        store.replace_models(name, [model])
    local = {
        **model,
        "provider": "ollama",
        "id": "local-strong",
        "free": True,
        "input_price": 0,
        "output_price": 0,
    }
    store.replace_models("ollama", [local])
    monkeypatch.setenv("TWT_OLLAMA_STRONG_MODEL", "local-strong")
    monkeypatch.setenv("TWT_DAILY_BUDGET_USD", "5")
    sent = []

    def handler(request):
        if request.url.path == "/api/status":
            return httpx.Response(200, json={"cloud": {"disabled": True}})
        body = json.loads(request.content)
        sent.append(body["model"])
        if body["model"] != "nebius-strong":
            return httpx.Response(500, json={"error": "fixture unavailable"})
        return httpx.Response(200, json=reply())

    _, status, headers = run(
        store,
        config,
        handler,
        body={
            "model": "route:strong",
            "messages": [{"role": "user", "content": "hello"}],
        },
    )
    assert status == 200
    assert sent == [
        "local-strong",
        "nebius-strong",
    ]
    trace = store.trace(headers["X-Trace-Id"])
    assert trace["route"] == "route:strong"
    assert [a["model"] for a in trace["attempts"] if a["called"]] == sent
    assert trace["provider"] == "nebius"
    assert trace["known_cost_usd"] == 0.05


def test_strong_uses_catalog_models_not_a_named_selection():
    provider = {"id": "nvidia", "strict": True, "trains_on_free_tier": False}
    models = [
        strong_row("nvidia", "model-a", False),
        strong_row("nvidia", "model-b", False),
        {**strong_row("nvidia", "model-c", False), "chat": False},
    ]
    assert eligible_models(models, provider, {"model": "route:strong"}) == models[:2]
    assert eligible_models(models, provider, {"model": "route:default"}) == models[:2]
    stale = {**provider, "strong_model": "model-a"}
    assert eligible_models(models, stale, {"model": "route:strong"}) == models[:2]

    provider = {"id": "google"}
    models = [
        strong_row("google", f"gemini-{variant}", False)
        for variant in (
            "3.1-flash-lite",
            "3.8-image",
            "3.9-live",
            "3.9-tts",
            "3.9-flash",
            "3.10-flash",
        )
    ]
    models.append(
        {**strong_row("google", "gemini-4-flash", False), "context_length": 4096}
    )
    assert [
        model["id"]
        for model in sorted(
            eligible_models(models, provider, {"model": "route:strong"}), key=model_rank
        )
    ] == ["gemini-3.10-flash", "gemini-3.9-flash"]


@pytest.mark.parametrize(
    ("route", "phase", "expected"),
    [
        ("route:strong", None, "gemini-3.10-pro-preview"),
        ("default", "google", "gemini-3.10-pro-preview"),
        ("default", None, "gemini-4-flash"),
    ],
)
def test_google_capability_before_price_for_strong_and_coding(
    store, monkeypatch, route, phase, expected
):
    config = setup(store, monkeypatch, 1, provider_ids=["google"])
    models = [
        {
            **strong_row("google", f"gemini-{variant}", False),
            "input_price": price,
            "output_price": price,
        }
        for variant, price in (
            ("4-flash", 1e-7),
            ("3.9-pro", 2e-7),
            ("3.10-pro-preview", 2e-6),
            ("3.10-pro-preview-alternate", 3e-6),
        )
    ]
    store.replace_models("google", models)
    sent = []

    def handler(request):
        sent.append(json.loads(request.content)["model"])
        return httpx.Response(200, json=reply())

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await Gateway(store, client, config).complete(
                {
                    "model": route,
                    "messages": [{"role": "user", "content": "hello"}],
                    "max_tokens": 8192,
                },
                "standard",
                None,
                max_cost=1 if phase else None,
                queue_phase=phase,
            )

    _, status, _ = asyncio.run(scenario())
    assert status == 200
    assert sent == [expected]


@pytest.mark.parametrize(
    ("route", "phase", "expected"),
    [
        ("route:strong", None, "vendor/coder-120b"),
        ("default", "nebius", "vendor/coder-120b"),
        ("default", None, "vendor/coder-27b"),
    ],
)
def test_coding_uses_parameter_size_before_price(
    store, monkeypatch, route, phase, expected
):
    config = setup(store, monkeypatch, 1, provider_ids=["nebius"])
    store.replace_models(
        "nebius",
        [
            {
                **strong_row("nebius", f"vendor/{name}", False),
                "input_price": price,
                "output_price": price,
            }
            for name, price in (
                ("coder-27b", 1e-7),
                ("coder-120b", 2e-7),
                ("safeguard-200b", 3e-7),
                ("prompt-guard-300b", 3e-7),
                ("nano-400b", 3e-7),
                ("lite-500b", 3e-7),
            )
        ],
    )

    async def scenario():
        transport = httpx.MockTransport(
            lambda request: httpx.Response(200, json=reply())
        )
        async with httpx.AsyncClient(transport=transport) as client:
            return await Gateway(store, client, config).complete(
                {**STRONG_REQUEST, "model": route, "max_tokens": 8192},
                max_cost=1 if phase else None,
                queue_phase=phase,
            )

    _, status, headers = asyncio.run(scenario())
    assert status == 200
    assert store.trace(headers["X-Trace-Id"])["model"] == expected


def test_strong_paid_fallback_still_obeys_budget(store, monkeypatch):
    config = setup(store, monkeypatch, 1)
    config[0]["strong_model"] = "chat"
    monkeypatch.setenv("TWT_DAILY_BUDGET_USD", "0")
    sent = []

    def handler(request):
        sent.append(request)
        return httpx.Response(200, json=reply())

    _, status, headers = run(
        store,
        config,
        handler,
        body={
            "model": "route:strong",
            "messages": [{"role": "user", "content": "hello"}],
        },
    )
    assert status != 200
    assert sent == []
    trace = store.trace(headers["X-Trace-Id"])
    assert not any(a["called"] for a in trace["attempts"])


def test_strong_ignores_strong_models_environment(store, monkeypatch):
    config = setup(store, monkeypatch, 1)
    monkeypatch.setenv("TWT_STRONG_MODELS", '{"p0":"chat"}')
    _, status, headers = run(
        store,
        config,
        lambda request: httpx.Response(200, json=reply()),
        body={
            "model": "route:strong",
            "messages": [{"role": "user", "content": "hello"}],
        },
    )
    assert status == 200
    assert store.trace(headers["X-Trace-Id"])["model"] == "chat"
    monkeypatch.setenv("TWT_STRONG_MODELS", '{"unknown":"chat"}')
    _, status, headers = run(
        store,
        config,
        lambda request: httpx.Response(200, json=reply()),
        body={
            "model": "route:strong",
            "messages": [{"role": "user", "content": "hello"}],
        },
    )
    assert status == 200
    assert store.trace(headers["X-Trace-Id"])["model"] == "chat"


def test_local_only_mode_never_adopts_hosted_strong_providers(store, monkeypatch):
    from twt.gateway import Gateway, create_app

    monkeypatch.setenv("TWT_OLLAMA_MODEL", "local-only")
    async_client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(500))
    )
    assert [p["id"] for p in Gateway(store, async_client).strong_providers] == [
        "ollama"
    ]
    # Constructing an app must preserve the same local-only boundary.
    create_app(store, async_client)
    import asyncio

    asyncio.run(async_client.aclose())


def strong_row(provider, model, free):
    return {
        "id": model,
        "provider": provider,
        "chat": True,
        "free": free,
        "tools": True,
        "json": True,
        "json_schema": True,
        "input_price": 0 if free else 0.001,
        "output_price": 0 if free else 0.002,
        "context_length": 100000,
        "rpm": 30,
        "daily": None,
    }


def test_strong_route_http_order_models_and_receipt(store, monkeypatch):
    hosted = {"google": True, "groq": True, "nebius": False}
    models = {name: f"{name}-strong" for name in hosted}
    for name, free in hosted.items():
        store.replace_models(name, [strong_row(name, models[name], free)])
    store.replace_models("ollama", [strong_row("ollama", "local-strong", True)])
    for env in (
        "GOOGLE_API_KEY",
        "GROQ_API_KEY",
        "NVIDIA_API_KEY",
        "MISTRAL_API_KEY",
        "OPENROUTER_API_KEY",
        "SAMBANOVA_API_KEY",
        "CLOUDFLARE_API_TOKEN",
        "NEBIUS_API_KEY",
    ):
        monkeypatch.delenv(env, raising=False)
    for env in ("GOOGLE_API_KEY", "GROQ_API_KEY", "NEBIUS_API_KEY"):
        monkeypatch.setenv(env, "test-only-placeholder")
    monkeypatch.delenv("TWT_OLLAMA_MODEL", raising=False)
    monkeypatch.setenv("TWT_STRONG_MODELS", json.dumps(models))
    monkeypatch.setenv("TWT_OLLAMA_STRONG_MODEL", "local-strong")
    monkeypatch.setenv("TWT_DAILY_BUDGET_USD", "5")
    sent = []

    def handler(request):
        if request.url.path == "/api/status":
            return httpx.Response(200, json={"cloud": {"disabled": True}})
        body = json.loads(request.content)
        sent.append((request.url.host, body["model"]))
        if body["model"] != "nebius-strong":
            return httpx.Response(500, json={"error": "fixture unavailable"})
        return httpx.Response(200, json=reply(prompt=100, completion=200))

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as upstream:
            app = create_app(store, upstream)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as api:
                response = await api.post(
                    "/v1/chat/completions",
                    json={
                        "model": "route:strong",
                        "messages": [{"role": "user", "content": "hello"}],
                    },
                )
                trace_id = response.headers["X-Trace-Id"]
                receipts = await api.post(
                    "/v1/receipts", json={"trace_ids": [trace_id]}
                )
                return response, receipts.json()["receipts"]

    response, receipts = asyncio.run(scenario())
    assert response.status_code == 200
    assert [model for _, model in sent] == [
        "local-strong",
        "nebius-strong",
    ]
    assert len(receipts) == 1
    receipt = receipts[0]
    expected = 100 * 0.001 + 200 * 0.002
    assert receipt["trace_id"] == response.headers["X-Trace-Id"]
    assert (receipt["provider"], receipt["model"]) == ("nebius", "nebius-strong")
    assert receipt["cost_usd"] == pytest.approx(expected)
    assert receipt["cost_complete"]
    assert receipt["http_status"] == 200
    assert receipt["billing_status"] == "complete"
    # The failed attempt reported no usage, so totals stay unknown.
    assert (receipt["known_prompt_tokens"], receipt["known_completion_tokens"]) == (
        100,
        200,
    )
    assert not receipt["usage_complete"]
    assert receipt["prompt_tokens"] is None
    trace = store.trace(receipt["trace_id"])
    assert [(a["provider"], a["model"]) for a in trace["attempts"] if a["called"]] == [
        ("ollama", "local-strong"),
        ("nebius", "nebius-strong"),
    ]


STRONG_REQUEST = {
    "model": "route:strong",
    "messages": [{"role": "user", "content": "hello"}],
}


def test_strong_stops_on_model_refusal(store, monkeypatch):
    config = setup(store, monkeypatch, 1, provider_ids=("nebius",))
    store.replace_models(
        "nebius",
        [
            strong_row("nebius", "first-model", False),
            {
                **strong_row("nebius", "second-model", False),
                "input_price": 0.002,
                "output_price": 0.004,
            },
        ],
    )
    sent = []

    def handler(request):
        model = json.loads(request.content)["model"]
        sent.append(model)
        if model == "first-model":
            return httpx.Response(
                403,
                json={
                    "error": {"message": "You do not have access to model first-model"}
                },
            )
        return httpx.Response(200, json=reply())

    _, status, headers = run(
        store,
        config,
        handler,
        body={
            "model": "route:strong",
            "messages": [{"role": "user", "content": "hello"}],
        },
    )
    assert status == 502
    assert sent == ["first-model"]
    trace = store.trace(headers["X-Trace-Id"])
    assert trace["model"] == "first-model"
    assert [
        (attempt["provider"], attempt["model"])
        for attempt in trace["attempts"]
        if attempt["called"]
    ] == [("nebius", "first-model")]


@pytest.mark.parametrize(
    ("status", "error", "falls_back"),
    [
        (401, {"status": "UNAUTHENTICATED"}, True),
        (403, {"code": "invalid_api_key"}, True),
        (403, {"metadata": {"limit_source": "openrouter_key_limit"}}, True),
        (400, {"message": "invalid parameter"}, False),
        (422, {"message": "invalid request body"}, False),
    ],
)
def test_strong_fallback_only_on_provider_auth_failure(
    store, monkeypatch, status, error, falls_back
):
    config = setup(store, monkeypatch, 2, provider_ids=("openrouter", "nebius"))
    store.replace_models(
        "openrouter",
        [
            strong_row("openrouter", "google/gemini-3.1-pro-preview", False),
            strong_row("openrouter", "google/gemini-3.8-flash", False),
        ],
    )
    calls = []

    def handler(request):
        calls.append((request.url.host, json.loads(request.content)["model"]))
        if request.url.host == "openrouter.test":
            return httpx.Response(status, json={"error": error})
        return httpx.Response(200, json=reply())

    _, status, headers = run(store, config, handler, body=STRONG_REQUEST)
    assert status == (200 if falls_back else 502)
    assert calls == [
        ("openrouter.test", "google/gemini-3.1-pro-preview"),
        *([("nebius.test", "chat")] if falls_back else []),
    ]
    trace = store.trace(headers["X-Trace-Id"])
    if error.get("metadata"):
        assert trace["attempts"][0]["cost_usd"] == 0


@pytest.mark.parametrize(
    ("provider", "error"),
    [
        (
            "groq",
            {
                "code": "rate_limit_exceeded",
                "message": "tokens per minute (TPM): Limit 2000",
            },
        ),
        ("p0", {"message": "Request body too large"}),
    ],
)
def test_strong_413_skips_provider_with_larger_request(
    store, monkeypatch, provider, error
):
    config = setup(store, monkeypatch, 2, provider_ids=(provider, "nebius"))
    store.replace_models(
        provider,
        [strong_row(provider, model, False) for model in ("first", "second")],
    )
    sent = []

    def handler(request):
        model = json.loads(request.content)["model"]
        sent.append((request.url.host, model))
        if request.url.host == f"{provider}.test":
            return httpx.Response(413, json={"error": error})
        return httpx.Response(200, json=reply())

    _, status, headers = run(
        store, config, handler, body={**STRONG_REQUEST, "max_tokens": 8192}
    )
    assert status == 200
    assert sent == [(f"{provider}.test", "first"), ("nebius.test", "chat")]
    failure = store.trace(headers["X-Trace-Id"])["attempts"][0]
    assert failure["http_status"] == 413
    assert failure["reason"] == "upstream HTTP 413 request too large"


@pytest.mark.parametrize(
    ("first_rate_limited", "alternate_empty"),
    [(False, False), (False, True), (True, False)],
)
def test_strong_skips_only_one_empty_reply(
    store, monkeypatch, first_rate_limited, alternate_empty
):
    config = setup(store, monkeypatch, 3, provider_ids=("groq", "nebius", "p2"))
    if not first_rate_limited:
        config.pop(0)
    store.replace_models(
        "nebius",
        [strong_row("nebius", name, False) for name in ("first", "second", "third")],
    )
    sent = []

    def handler(request):
        model = json.loads(request.content)["model"]
        sent.append((request.url.host, model))
        if request.url.host == "groq.test":
            return httpx.Response(429, headers={"Retry-After": "1"})
        payload = reply()
        if model == "first" or (model == "second" and alternate_empty):
            payload["choices"][0]["message"].update(
                content=None, reasoning_content="Reasoning only."
            )
        return httpx.Response(200, json=payload)

    payload, status, headers = run(store, config, handler, body=STRONG_REQUEST)
    assert status == (502 if alternate_empty else 200)
    assert sent == [
        *([("groq.test", "chat")] if first_rate_limited else []),
        ("nebius.test", "first"),
        ("nebius.test", "second"),
    ]
    trace = store.trace(headers["X-Trace-Id"])
    nebius = [a for a in trace["attempts"] if a["provider"] == "nebius"]
    assert all(
        a["called"] and a["http_status"] == 200 and a["cost_usd"] > 0 for a in nebius
    )
    assert "no content" in nebius[0]["reason"]
    if alternate_empty:
        assert "no content" in payload["error"]["message"]


def test_strong_empty_reply_can_skip_to_next_provider(store, monkeypatch):
    config = setup(store, monkeypatch)

    def handler(request):
        payload = reply()
        if request.url.host == "p0.test":
            payload["choices"][0]["message"]["content"] = None
        return httpx.Response(200, json=payload)

    _, status, headers = run(store, config, handler, body=STRONG_REQUEST)
    assert status == 200 and headers["X-Provider-Used"] == "p1"
    assert [a["provider"] for a in store.trace(headers["X-Trace-Id"])["attempts"]] == [
        "p0",
        "p1",
    ]


def google_quota_error(*quotas):
    return {
        "status": "RESOURCE_EXHAUSTED",
        "details": [
            {
                "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                "violations": [{"quotaId": quota} for quota in quotas],
            }
        ],
    }


@pytest.mark.parametrize(
    "quota", ["GenerateRequestsPerDayPerProjectPerModel", "GenerateRequests-FreeTier"]
)
def test_strong_google_quota_exhaustion_falls_back_until_reset(
    store, monkeypatch, quota
):
    config = setup(store, monkeypatch, 2, provider_ids=("google", "nebius"))
    store.replace_models(
        "google",
        [
            strong_row("google", "gemini-3.1-pro-preview", False),
            strong_row("google", "gemini-3.8-flash", False),
        ],
    )
    calls = []

    def handler(request):
        model = json.loads(request.content)["model"]
        calls.append(model)
        if request.url.host == "google.test" and len(calls) == 1:
            return httpx.Response(
                429,
                json=[
                    {
                        "error": google_quota_error(
                            "GenerateRequestsPerMinutePerProjectPerModel-FreeTier",
                            quota,
                        )
                    }
                ],
            )
        return httpx.Response(200, json=reply())

    async def scenario():
        clock = 100.0
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            gateway = Gateway(store, client, config, clock=lambda: clock)
            for expected in ("nebius", "nebius", "google"):
                _, status, headers = await gateway.complete(STRONG_REQUEST)
                assert status == 200 and headers["X-Provider-Used"] == expected
                trace = store.trace(headers["X-Trace-Id"])
                if len(calls) == 2:
                    assert trace["attempts"][0]["http_status"] == 429
                    assert "provider quota exhausted" in trace["attempts"][0]["reason"]
                    reset = gateway.provider_quota_resets["google"]
                    assert reset > clock
                elif expected == "nebius":
                    assert not trace["attempts"][0]["called"]
                    clock = reset

    asyncio.run(scenario())
    assert calls == ["gemini-3.1-pro-preview", "chat", "chat", "gemini-3.1-pro-preview"]


def test_google_quota_window_ends_at_midnight_pacific_across_dst():
    payload = {"error": google_quota_error("GenerateRequestsPerDay")}
    assert (
        google_quota_window(payload, datetime(2026, 11, 1, 7, tzinfo=UTC)) == 25 * 3600
    )


def test_strong_429_allows_one_more_catalog_attempt(store, monkeypatch):
    config = setup(store, monkeypatch, 2, provider_ids=("google", "nebius"))
    store.replace_models(
        "google",
        [strong_row("google", f"model-{index}", False) for index in range(7)],
    )
    store.replace_models("nebius", [strong_row("nebius", "nebius-strong", False)])
    sent = []

    def handler(request):
        model = json.loads(request.content)["model"]
        sent.append(model)
        if model.startswith("model-"):
            return httpx.Response(
                429,
                json={
                    "error": {
                        "message": "rate-limited " + model,
                        **google_quota_error(
                            "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"
                        ),
                    }
                },
            )
        return httpx.Response(200, json=reply())

    _, status, headers = run(
        store,
        config,
        handler,
        body={
            "model": "route:strong",
            "messages": [{"role": "user", "content": "hello"}],
        },
    )
    assert status == 502
    assert sent == ["model-0", "model-1"]
    assert store.trace(headers["X-Trace-Id"])["model"] == "model-1"


@pytest.mark.parametrize(
    ("queue_phase", "max_cost", "retry_succeeds", "expected_calls", "status"),
    [
        (None, None, False, 2, 502),
        ("google", 2.448, True, 2, 200),
        ("google", 1.224, False, 1, 502),
    ],
)
def test_strong_timeout_retries_same_model_only(
    store, monkeypatch, queue_phase, max_cost, retry_succeeds, expected_calls, status
):
    config = setup(store, monkeypatch, 2, provider_ids=("google", "nebius"))
    store.replace_models(
        "google",
        [
            strong_row("google", "gemini-3.1-pro-preview", False),
            strong_row("google", "gemini-3.8-flash", False),
        ],
    )
    sent = []

    def handler(request):
        sent.append(json.loads(request.content)["model"])
        if retry_succeeds and len(sent) == 2:
            return httpx.Response(200, json=reply())
        raise httpx.ReadTimeout("test", request=request)

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await Gateway(store, client, config).complete(
                {**STRONG_REQUEST, "max_tokens": 100},
                max_cost=max_cost,
                queue_phase=queue_phase,
            )

    payload, actual_status, headers = asyncio.run(scenario())
    assert actual_status == status
    assert sent == ["gemini-3.1-pro-preview"] * expected_calls
    if not retry_succeeds:
        assert "timeout" in payload["error"]["message"]
    trace = store.trace(headers["X-Trace-Id"])
    assert not trace["cost_complete"]
    assert trace["cost_upper_bound_usd"] == pytest.approx(
        1.274 if retry_succeeds else expected_calls * 1.224
    )


@pytest.mark.parametrize(("override", "expected"), [(None, 120), ("42.5", 42.5)])
def test_gateway_upstream_timeout_setting(store, monkeypatch, override, expected):
    if override is None:
        monkeypatch.delenv("TWT_UPSTREAM_TIMEOUT_SECONDS", raising=False)
    else:
        monkeypatch.setenv("TWT_UPSTREAM_TIMEOUT_SECONDS", override)
    client_cls = httpx.AsyncClient
    timeouts = []

    def client(*args, **kwargs):
        timeouts.append(kwargs["timeout"])
        return client_cls(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)

    async def scenario():
        app = create_app(store=store, configuration=[])
        async with app.router.lifespan_context(app):
            pass

    asyncio.run(scenario())
    assert timeouts == [expected]


def mixed_strong_config(store, monkeypatch):
    config = setup(store, monkeypatch, 3)
    for provider, name, free in zip(
        config, ["nebius", "nvidia", "openrouter"], [False, True, True]
    ):
        old = provider["id"]
        provider["id"] = name
        provider["strong_model"] = f"{name}-strong"
        model = next(m for m in store.models() if m["provider"] == old)
        model.update(
            provider=name,
            id=f"{name}-strong",
            free=free,
            input_price=0 if free else 0.001,
            output_price=0 if free else 0.002,
        )
        store.replace_models(name, [model])
    store.replace_models(
        "ollama", [{**model, "provider": "ollama", "id": "local-strong"}]
    )
    monkeypatch.setenv("TWT_OLLAMA_STRONG_MODEL", "local-strong")
    monkeypatch.setenv("TWT_DAILY_BUDGET_USD", "5")
    return config


def test_strong_route_skips_free_models_without_dispatch(store, monkeypatch):
    # #1495: free fallbacks burn coder budgets without completing work.
    # Strong tries paid candidates only, then fails fast.
    config = mixed_strong_config(store, monkeypatch)
    monkeypatch.delenv("TWT_OLLAMA_STRONG_MODEL", raising=False)
    sent = []

    def handler(request):
        model = json.loads(request.content)["model"]
        sent.append(model)
        return httpx.Response(500, json={"error": "fixture unavailable"})

    _, status, _ = run(
        store,
        config,
        handler,
        body={
            "model": "route:strong",
            "messages": [{"role": "user", "content": "hello"}],
        },
    )
    assert status != 200
    assert sent == ["nebius-strong"]


def test_strong_route_falls_through_to_nebius_when_local_unavailable(
    store, monkeypatch
):
    config = mixed_strong_config(store, monkeypatch)
    sent = []

    def handler(request):
        if request.url.path == "/api/status":
            raise httpx.ConnectError("ollama down", request=request)
        model = json.loads(request.content)["model"]
        sent.append(model)
        if model != "nebius-strong":
            return httpx.Response(500, json={"error": "fixture unavailable"})
        return httpx.Response(200, json=reply(prompt=100, completion=200))

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as up:
            app = create_app(store, up, config)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as api:
                response = await api.post("/v1/chat/completions", json=STRONG_REQUEST)
                receipts = await api.post(
                    "/v1/receipts", json={"trace_ids": [response.headers["X-Trace-Id"]]}
                )
                return response, receipts.json()["receipts"]

    response, receipts = asyncio.run(scenario())
    assert response.status_code == 200
    assert sent == ["nebius-strong"]
    assert len(receipts) == 1
    assert (receipts[0]["provider"], receipts[0]["model"]) == (
        "nebius",
        "nebius-strong",
    )
    assert receipts[0]["cost_usd"] == pytest.approx(100 * 0.001 + 200 * 0.002)


def test_local_only_unavailable_is_not_rate_limited_and_never_replays(
    store, monkeypatch
):
    monkeypatch.setenv("TWT_OLLAMA_MODEL", "local-only")
    store.replace_models("ollama", [strong_row("ollama", "local-only", True)])
    sleeps = []

    async def sleep(delay):
        sleeps.append(delay)

    def handler(request):
        assert request.url.path == "/api/status"
        raise httpx.ConnectError("ollama down", request=request)

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await Gateway(store, client, sleep=sleep).complete(STRONG_REQUEST)

    payload, status, _ = asyncio.run(scenario())
    error = payload["error"]
    assert status == 503
    assert error["rate_limited_only"] is False
    assert "local Ollama unavailable" in error["message"]
    assert sleeps == []
