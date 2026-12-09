import json
import os
from uuid import uuid4

import httpx
import pytest

DEEPSEEK_CODING = "deepseek-ai/DeepSeek-V4-Pro-0813"
MODELS = (
    "route:coding",
    "route:strong",
    "route:fast",
    "route:default",
    "nebius/zai-org/GLM-5.3-Flash",
    "nvidia/z-ai/glm-5.3-flash",
    "google/models/gemini-3.1-flash-lite",
)


@pytest.fixture(scope="module")
def gateway():
    socket = os.environ.get("TWT_CANARY_SOCKET")
    port = os.environ.get("TWT_CANARY_PORT")
    if not socket and not port:
        pytest.skip("set TWT_CANARY_SOCKET or TWT_CANARY_PORT for the live TwT gateway")
    if socket and port:
        pytest.fail("set only one of TWT_CANARY_SOCKET or TWT_CANARY_PORT")
    session = f"twt-routing-canary-{uuid4()}"
    print(f"Canary session: {session}")
    with httpx.Client(
        base_url=f"http://127.0.0.1:{int(port) if port else 80}/v1",
        transport=httpx.HTTPTransport(uds=socket, trust_env=False),
        headers={"X-Session-Id": session, "X-Max-Cost-Usd": "0.01"},
        timeout=150,
        trust_env=False,
    ) as client:
        yield client


def test_live_output_exhaustion_does_not_cool_coding_model(gateway):
    if os.environ.get("TWT_TEST_OUTPUT_EXHAUSTION") != "1":
        pytest.skip("requires an isolated DeepSeek coding canary")
    body = {
        "model": "route:coding",
        "messages": [
            {
                "role": "user",
                "content": "Call record_canary with marker twt-ok. Do not answer in plain text.",
            }
        ],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "record_canary",
                    "parameters": {
                        "type": "object",
                        "properties": {"marker": {"type": "string"}},
                        "required": ["marker"],
                    },
                },
            }
        ],
        "tool_choice": {"type": "function", "function": {"name": "record_canary"}},
        "temperature": 0,
    }
    headers = {"X-Max-Cost-Usd": "0.05"}
    exhausted = gateway.post(
        "/chat/completions", json={**body, "max_tokens": 1}, headers=headers
    )
    assert exhausted.status_code == 502
    (attempt,) = exhausted.json()["error"]["attempts"]
    assert attempt["model"] == DEEPSEEK_CODING
    assert "finish_reason length" in attempt["reason"]
    recovered = gateway.post(
        "/chat/completions", json={**body, "max_tokens": 4096}, headers=headers
    )
    assert recovered.status_code == 200
    assert recovered.json()["model"] == DEEPSEEK_CODING
    (call,) = recovered.json()["choices"][0]["message"]["tool_calls"]
    assert call["function"]["name"] == "record_canary"
    assert json.loads(call["function"]["arguments"]) == {"marker": "twt-ok"}
    for response in (exhausted, recovered):
        trace = response.headers["X-Trace-Id"]
        (receipt,) = gateway.post("/receipts", json={"trace_ids": [trace]}).json()[
            "receipts"
        ]
        assert receipt["http_status"] == response.status_code
        assert receipt["cost_complete"] and 0 <= receipt["cost_usd"] <= 0.05
        print(
            f"HTTP {response.status_code}: trace {trace}, USD {receipt['cost_usd']:.8f}"
        )


@pytest.mark.parametrize("route", MODELS)
def test_live_curated_routes(gateway, route, tmp_path):
    body = {
        "model": route,
        "messages": [{"role": "user", "content": "Reply with exactly OK."}],
        "max_tokens": 256,
        "temperature": 0,
    }
    if route == "route:coding":
        body["messages"][0]["content"] = (
            "Call record_canary with marker twt-ok. Do not answer in plain text."
        )
        body["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": "record_canary",
                    "description": "Record the supplied marker.",
                    "parameters": {
                        "type": "object",
                        "properties": {"marker": {"$ref": "#/$defs/Marker"}},
                        "required": ["marker"],
                        "$defs": {"Marker": {"type": "string", "enum": ["twt-ok"]}},
                    },
                },
            }
        ]
        body["tool_choice"] = {
            "type": "function",
            "function": {"name": "record_canary"},
        }
    response = gateway.post("/chat/completions", json=body)
    payload = response.json()
    trace = response.headers.get("X-Trace-Id")
    assert trace, f"{route}: HTTP {response.status_code} without a trace"
    result = gateway.post("/receipts", json={"trace_ids": [trace]})
    assert result.status_code == 200, f"{route}: receipt HTTP {result.status_code}"
    (receipt,) = result.json()["receipts"]
    provider = receipt["provider"]
    cost = receipt["cost_usd"]
    receipt_path = tmp_path / "receipt.json"
    with os.fdopen(
        os.open(receipt_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
        "w",
        encoding="utf-8",
    ) as file:
        json.dump(
            {
                "requested_model": route,
                "receipt": receipt,
                "error": {
                    key: value
                    for key, value in payload.get("error", {}).items()
                    if key in {"type", "attempts", "overloaded_attempts"}
                },
            },
            file,
        )
    print(f"{route}: private receipt at {receipt_path}")
    assert receipt["http_status"] == response.status_code
    assert receipt["trace_id"] == trace
    assert response.status_code == 200
    assert provider and receipt["model"] and payload.get("model")
    assert response.headers["X-Provider-Used"] == provider
    if "/" in route:
        assert f"{provider}/{receipt['model']}" == route
    assert receipt["cost_complete"] and cost is not None and 0 <= cost <= 0.01
    assert float(response.headers["X-Cost-Usd"]) == cost
    message = payload["choices"][0]["message"]
    if route == "route:coding":
        (call,) = message["tool_calls"]
        assert call["function"]["name"] == "record_canary"
        assert json.loads(call["function"]["arguments"]) == {"marker": "twt-ok"}
    elif "/" in route:
        assert message["content"].strip() in {"OK", "OK."}
    else:
        assert message["content"].strip() == "OK"
