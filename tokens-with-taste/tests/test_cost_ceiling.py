import asyncio
import random
import uuid

import httpx
import pytest
from test_gateway import REQUEST, reply, setup
from twt.gateway import Gateway, create_app
from twt.store import now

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


def test_openai_requires_budget_and_charges_cached_usage(store, monkeypatch):
    monkeypatch.setenv("TWT_ENABLED_PROVIDERS", "openai")
    config = setup(store, monkeypatch, count=1, provider_ids=["openai"])
    model = store.models()[0]
    store.replace_models("openai", [{**model, "cached_input_price": 0.0001}])

    def skip(_):
        pytest.fail("OpenAI dispatched without sufficient headroom")

    assert run(store, config, skip, None)[1] == 503
    assert run(store, config, skip, 1.0)[1] == 503
    payload = reply(prompt=30, completion=10)
    payload["usage"]["prompt_tokens_details"] = {"cached_tokens": 20}
    _, status, headers = run(
        store, config, lambda _: httpx.Response(200, json=payload), BOUND
    )
    assert status == 200
    assert store.trace(headers["X-Trace-Id"])["cost_usd"] == pytest.approx(0.032)
    assert store.openai_spend_today()["cost_usd"] == pytest.approx(0.032)


def test_openai_tripwire_blocks_upstream_and_reports_spend(store, monkeypatch):
    monkeypatch.setenv("TWT_ENABLED_PROVIDERS", "openai")
    config = setup(store, monkeypatch, count=1, provider_ids=["openai"])
    trace_id = str(uuid.uuid4())
    store.save_trace(
        {
            "trace_id": trace_id,
            "timestamp": now(),
            "attempts": [{"provider": "openai", "called": True, "cost_usd": 20.01}],
        }
    )
    report = store.openai_spend_today(split=True)
    assert report["blocked"]
    assert report["traces"] == [
        {"trace_id": trace_id, "cost_usd": 20.01, "unproven_attempts": 0}
    ]
    _, status, _ = run(
        store, config, lambda _: pytest.fail("OpenAI dispatched after tripwire"), BOUND
    )
    assert status == 503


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
