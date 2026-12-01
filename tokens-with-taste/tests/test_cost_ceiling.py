import asyncio
import json
import random

import httpx
import pytest
from test_gateway import REQUEST, reply, setup
from twt.gateway import Gateway, create_app

OVERLOAD = {"error": {"message": "System is overloaded"}}
# setup() prices: 0.001 in, 0.002 out. With max_tokens 100 the prompt rounds to
# 1024 tokens, so one attempt reserves 1024 * 0.001 + 100 * 0.002 = 1.224.
BOUND = 1.224
BODY = {**REQUEST, "max_tokens": 100}


def run(store, config, handler, max_cost, body=BODY):
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await Gateway(store, client, config).complete(
                body, max_cost=max_cost
            )

    return asyncio.run(scenario())


def worst_case(trace):
    return sum(
        a["cost_usd"] if a["cost_usd"] is not None else a["cost_upper_bound_usd"]
        for a in trace["attempts"]
        if a["called"]
    )


def test_ceiling_below_worst_case_never_dispatches(store, monkeypatch):
    config = setup(store, monkeypatch, count=1)
    _, status, headers = run(
        store, config, lambda _: pytest.fail("dispatched over the ceiling"), 1.2
    )
    trace = store.trace(headers["X-Trace-Id"])
    assert status == 503
    assert not any(a["called"] for a in trace["attempts"])
    assert trace["attempts"][0]["reason"].startswith("request cost ceiling: worst case")
    assert trace["attempts"][0]["request"] is None
    assert trace["billing_status"] == "none"
    assert trace["provider"] is None


def test_ceiling_at_worst_case_dispatches(store, monkeypatch):
    config = setup(store, monkeypatch, count=1)
    _, status, headers = run(
        store, config, lambda _: httpx.Response(200, json=reply()), BOUND
    )
    assert status == 200
    assert store.trace(headers["X-Trace-Id"])["cost_usd"] == pytest.approx(0.05)


def test_failed_attempt_reservation_counts_before_fallback(store, monkeypatch):
    config = setup(store, monkeypatch)
    calls = []

    def handler(request):
        calls.append(request.url.host)
        return httpx.Response(529, json=OVERLOAD)

    _, _, headers = run(store, config, handler, 2 * BOUND - 0.001)
    trace = store.trace(headers["X-Trace-Id"])
    assert len(calls) == 1
    assert trace["cost_upper_bound_usd"] == pytest.approx(BOUND)
    assert trace["attempts"][1]["reason"].startswith("request cost ceiling")

    calls.clear()
    _, _, headers = run(store, config, handler, 2 * BOUND)
    assert len(calls) == 2
    assert store.trace(headers["X-Trace-Id"])["cost_upper_bound_usd"] == pytest.approx(
        2 * BOUND
    )


def test_zero_ceiling_still_allows_zero_priced_free_models(store, monkeypatch):
    config = setup(store, monkeypatch, count=1)
    model = store.models()[0]
    store.replace_models(
        "p0", [{**model, "free": True, "input_price": 0, "output_price": 0}]
    )
    _, status, headers = run(
        store, config, lambda _: httpx.Response(200, json=reply()), 0
    )
    assert status == 200
    assert store.trace(headers["X-Trace-Id"])["cost_usd"] == 0


def test_unboundable_paid_attempt_is_refused_under_a_ceiling(store, monkeypatch):
    config = setup(store, monkeypatch, count=1)
    # No max_tokens in the request and no catalog output cap: no finite worst case.
    _, status, headers = run(
        store, config, lambda _: pytest.fail("unbounded dispatch"), 100.0, REQUEST
    )
    trace = store.trace(headers["X-Trace-Id"])
    assert status == 503
    assert trace["attempts"][0]["reason"] == (
        "request cost ceiling: paid attempt cost cannot be bounded"
    )


def test_no_ceiling_keeps_existing_behavior(store, monkeypatch):
    config = setup(store, monkeypatch, count=1)
    _, status, _ = run(store, config, lambda _: httpx.Response(200, json=reply()), None)
    assert status == 200


def test_randomized_fallbacks_never_exceed_the_ceiling(store, monkeypatch):
    config = setup(store, monkeypatch, count=4)
    rng = random.Random(1464)
    for _ in range(60):
        ceiling = rng.uniform(0, 5 * BOUND)
        outcomes = iter(rng.choice([200, 500, 529, "timeout"]) for _ in range(8))

        def handler(_, outcomes=outcomes):
            outcome = next(outcomes)
            if outcome == "timeout":
                raise httpx.ReadTimeout("no usage delivered")
            if outcome == 200:
                return httpx.Response(200, json=reply(prompt=900, completion=100))
            return httpx.Response(outcome, json=OVERLOAD)

        _, _, headers = run(store, config, handler, ceiling)
        assert worst_case(store.trace(headers["X-Trace-Id"])) <= ceiling + 1e-12


def asgi(store, config, handler, call):
    async def scenario():
        upstream = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        app = create_app(store, client=upstream, configuration=config)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost"
        ) as client:
            return await call(client)

    return asyncio.run(scenario())


def queue_request(store, config, handler, phase, ceiling, **body):
    return asgi(
        store,
        config,
        handler,
        lambda c: c.post(
            "/v1/chat/completions",
            json={**BODY, "model": "route:strong", **body},
            headers={"X-TwT-Queue-Phase": phase, "X-Max-Cost-Usd": str(ceiling)},
        ),
    )


def test_queue_free_phase_uses_only_zero_priced_candidates(store, monkeypatch):
    config = setup(store, monkeypatch, 3, ["google", "nebius", "groq"])
    row = next(m for m in store.models() if m["provider"] == "google")
    store.replace_models(
        "google",
        [
            {**row, "id": name, "free": flag, "input_price": 0, "output_price": 0}
            for name, flag in [("a-26b", False), ("b-26b", True)]
        ],
    )
    called = []

    def upstream(request):
        assert request.url.host == "google.test"
        model = json.loads(request.content)["model"]
        called.append(model)
        if model == "a-26b":
            return httpx.Response(503, json={"error": "unavailable"})
        return httpx.Response(200, json=reply())

    response = queue_request(store, config, upstream, "free", 0)
    assert response.status_code == 200
    assert called == ["a-26b", "b-26b"]
    trace = store.trace(response.headers["X-Trace-Id"])
    assert trace["queue_phase"] == "free"
    assert trace["attempts"][0]["reason"] == "upstream HTTP 503"
    assert trace["cost_usd"] == 0


@pytest.mark.parametrize(("ceiling", "can_fall_back"), [(0.05, True), (0.0248, False)])
def test_queue_nebius_fallback_respects_ceiling_after_billed_reasoning_only_reply(
    store, monkeypatch, ceiling, can_fall_back
):
    config = setup(store, monkeypatch, 2, ["groq", "nebius"])
    row = next(m for m in store.models() if m["provider"] == "nebius")
    store.replace_models(
        "nebius",
        [
            {**row, "id": "cheap-1.7b", "input_price": 1e-7, "output_price": 1e-7},
            {**row, "id": "nano-30b", "input_price": 1e-7, "output_price": 1e-7},
            {**row, "id": "short-output-27b", "max_output_tokens": 4096},
            {**row, "id": "no-tools-27b", "tools": False},
            {**row, "id": "unknown-price-20b", "input_price": None},
            {**row, "id": "reasoner-30b", "input_price": 1e-5, "output_price": 2e-5},
            {**row, "id": "coder-27b", "input_price": 2e-5, "output_price": 4e-5},
        ],
    )
    called = []

    def upstream(request):
        assert request.url.host == "nebius.test"
        model = json.loads(request.content)["model"]
        called.append(model)
        if model == "reasoner-30b":
            payload = reply(reasoning=20, finish="length")
            payload["choices"][0]["message"].update(
                content="", reasoning_content="thinking", function_call={}
            )
            return httpx.Response(200, json=payload)
        return httpx.Response(200, json=reply())

    response = queue_request(store, config, upstream, "nebius", ceiling)
    assert response.status_code == (200 if can_fall_back else 502)
    trace = store.trace(response.headers["X-Trace-Id"])
    assert trace["queue_phase"] == "nebius"
    first, second, *_ = trace["attempts"]
    assert first["http_status"] == 200
    assert "no content" in first["reason"]
    assert first["cost_usd"] == pytest.approx(0.0005)
    assert second["model"] == "coder-27b"
    if can_fall_back:
        assert called == ["reasoner-30b", "coder-27b"]
        assert trace["cost_usd"] == pytest.approx(
            first["cost_usd"] + second["cost_usd"]
        )
    else:
        assert not second["called"] and "cost ceiling" in second["reason"]
        assert called == ["reasoner-30b"]
        assert trace["cost_usd"] == first["cost_usd"]


def test_queue_google_phase_uses_only_paid_google_candidates(store, monkeypatch):
    """Paid google phase: priced google coding models only, free excluded."""
    config = setup(store, monkeypatch, 3, ["google", "nebius", "groq"])
    row = next(m for m in store.models() if m["provider"] == "google")
    store.replace_models(
        "google",
        [
            {**row, "id": "paid-flash", "input_price": 2.5e-7, "output_price": 1.5e-6},
            {
                **row,
                "id": "free-lite",
                "input_price": 0,
                "output_price": 0,
                "free": True,
            },
            {
                **row,
                "id": "no-tools",
                "input_price": 2.5e-7,
                "output_price": 1.5e-6,
                "tools": False,
            },
        ],
    )
    called = []

    def upstream(request):
        assert request.url.host == "google.test"
        model = json.loads(request.content)["model"]
        called.append(model)
        return httpx.Response(200, json=reply())

    response = queue_request(store, config, upstream, "google", 0.5)
    assert response.status_code == 200
    assert called == ["paid-flash"]
    trace = store.trace(response.headers["X-Trace-Id"])
    assert trace["queue_phase"] == "google"


def test_queue_nebius_stops_on_first_invalid_response(store, monkeypatch):
    config = setup(store, monkeypatch, 1, ["nebius"])
    row = store.models()[0]
    store.replace_models("nebius", [{**row, "id": f"model-{n}-20b"} for n in range(8)])
    called = []

    def upstream(request):
        called.append(json.loads(request.content)["model"])
        return httpx.Response(200, json={"choices": []})

    response = queue_request(store, config, upstream, "nebius", 100)
    assert response.status_code == 502
    assert called == ["model-0-20b"]


@pytest.mark.parametrize(
    "phase, ceiling, body",
    [
        ("free", 1, {}),
        ("nebius", 0, {}),
        ("google", 0, {}),
        ("other", 1, {}),
        ("free", 0, {"model": "explicit-pin"}),
        ("free", 0, {"model": "default", "provider_models": {"p0": "chat"}}),
    ],
)
def test_queue_phase_rejects_unbounded_or_pinned_routes(
    store, monkeypatch, phase, ceiling, body
):
    config = setup(store, monkeypatch, 1)
    response = queue_request(
        store, config, lambda _: pytest.fail("dispatched"), phase, ceiling, **body
    )
    assert response.status_code == 400


@pytest.mark.parametrize("value", ["-1", "nan", "inf", "abc", ""])
def test_http_rejects_invalid_ceiling(store, monkeypatch, value):
    config = setup(store, monkeypatch, count=1)
    response = asgi(
        store,
        config,
        lambda _: pytest.fail("dispatched"),
        lambda c: c.post(
            "/v1/chat/completions", json=BODY, headers={"X-Max-Cost-Usd": value}
        ),
    )
    assert response.status_code == 400


def test_http_passes_ceiling_and_advertises_feature(store, monkeypatch):
    config = setup(store, monkeypatch, count=1)
    response = asgi(
        store,
        config,
        lambda _: pytest.fail("dispatched over the ceiling"),
        lambda c: c.post(
            "/v1/chat/completions", json=BODY, headers={"X-Max-Cost-Usd": "0.5"}
        ),
    )
    assert response.status_code == 503
    models = asgi(store, config, lambda _: None, lambda c: c.get("/v1/models"))
    assert "request_cost_ceiling" in models.json()["features"]
