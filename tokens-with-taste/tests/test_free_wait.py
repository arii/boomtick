import asyncio

import httpx
import pytest
from test_gateway import REQUEST, reply, setup
from twt.gateway import Gateway, create_app


def free_first(store, monkeypatch):
    configuration = setup(store, monkeypatch)
    model = store.models()[0]
    model.update(free=True, input_price=0, output_price=0, rpm=100)
    store.replace_models("p0", [model])
    return configuration


@pytest.mark.parametrize("error_type", [httpx.ReadTimeout, httpx.ConnectError])
@pytest.mark.parametrize("free", [True, False])
@pytest.mark.parametrize("recovery_elapsed", [250, 301])
def test_free_transport_failure_cools_down_then_recovers(
    store, monkeypatch, error_type, free, recovery_elapsed
):
    configuration = (
        free_first(store, monkeypatch) if free else setup(store, monkeypatch)
    )
    can_wait = free and error_type is httpx.ReadTimeout
    clock = [100.0]
    calls = []
    sleeps = []

    async def sleep(delay):
        sleeps.append(delay)
        clock[0] += delay

    def handler(request):
        calls.append(request.url.host)
        if len(calls) == 1:
            raise error_type("provider unavailable", request=request)
        return httpx.Response(200, json=reply())

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            gateway = Gateway(
                store, client, configuration, clock=lambda: clock[0], sleep=sleep
            )
            _, status, headers = await gateway.complete(REQUEST)
            assert status == 200 and headers["X-Provider-Used"] == "p1"
            first = store.trace(headers["X-Trace-Id"])
            assert first["cost_complete"] is free
            assert first["attempts"][0]["cost_usd"] == (0 if free else None)
            _, status, headers = await gateway.complete(REQUEST)
            assert status == 200
            assert headers["X-Provider-Used"] == "p1"
            skipped = store.trace(headers["X-Trace-Id"])["attempts"][0]
            assert skipped["called"] is False
            assert skipped["reason"] == (
                "provider cooldown: upstream connection error"
                if error_type is httpx.ConnectError
                else "transport failure cooldown"
            )
            clock[0] += recovery_elapsed
            _, status, headers = await gateway.complete(REQUEST)
            expected = "p1" if not can_wait and recovery_elapsed < 300 else "p0"
            assert status == 200 and headers["X-Provider-Used"] == expected
            expected_cost = 0 if free and expected == "p0" else 0.05
            assert float(headers["X-Cost-Usd"]) == pytest.approx(expected_cost)

    asyncio.run(scenario())
    assert calls == [
        "p0.test",
        "p1.test",
        "p1.test",
        "p1.test" if not can_wait and recovery_elapsed < 300 else "p0.test",
    ]
    assert sleeps == ([50] if can_wait and recovery_elapsed == 250 else [])


def test_local_free_rpm_wait_does_not_spend_paid(store, monkeypatch):
    configuration = free_first(store, monkeypatch)
    model = store.models()[0]
    model["rpm"] = 1
    store.replace_models("p0", [model])
    clock = [100.0]
    sleeps = []

    async def sleep(delay):
        sleeps.append(delay)
        clock[0] += delay

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, json=reply()))
        ) as client:
            gateway = Gateway(
                store, client, configuration, clock=lambda: clock[0], sleep=sleep
            )
            await gateway.complete(REQUEST)
            _, _, headers = await gateway.complete(REQUEST)
            assert headers["X-Provider-Used"] == "p0"

    asyncio.run(scenario())
    assert sleeps == [60]


def test_502_retains_known_cost_header(store, monkeypatch):
    configuration = free_first(store, monkeypatch)

    def handler(request):
        if request.url.host == "p0.test":
            return httpx.Response(429, headers={"Retry-After": "120"}, json={})
        return httpx.Response(
            200,
            json={
                "choices": [],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20},
            },
        )

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as upstream:
            app = create_app(store, upstream, configuration)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://localhost"
            ) as client:
                response = await client.post("/v1/chat/completions", json=REQUEST)
                assert response.status_code == 502
                assert float(response.headers["x-cost-usd"]) == pytest.approx(0.05)
                assert store.trace(response.headers["x-trace-id"])["cost_complete"]

    asyncio.run(scenario())
