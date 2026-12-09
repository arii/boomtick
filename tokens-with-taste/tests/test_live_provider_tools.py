import json
import os
from uuid import uuid4

import httpx
import pytest

TOOL = {
    "name": "record_canary",
    "description": "Record a verification marker.",
    "parameters": {
        "type": "object",
        "properties": {"marker": {"type": "string"}},
        "required": ["marker"],
        "additionalProperties": False,
    },
}


@pytest.mark.parametrize(
    ("provider", "limit", "ceiling"),
    [
        ("amd-tokenlab", "max_tokens", "0"),
        ("openai", "max_completion_tokens", "0.01"),
    ],
)
def test_live_provider_tool_call(provider, limit, ceiling):
    port = os.environ.get("TWT_PROVIDER_CANARY_PORT")
    if not port:
        pytest.skip("set TWT_PROVIDER_CANARY_PORT to an isolated synced gateway")
    session = f"provider-canary-{uuid4()}"
    with httpx.Client(
        base_url=f"http://127.0.0.1:{int(port)}/v1",
        headers={"X-Session-Id": session, "X-Max-Cost-Usd": ceiling},
        timeout=150,
        trust_env=False,
    ) as gateway:
        listing = gateway.get("/models")
        listing.raise_for_status()
        models = {row["id"]: row for row in listing.json()["data"] if row["tools"]}
        candidates = [row for row in models.values() if row["provider"] == provider]
        if provider == "openai":
            candidates = [
                row for row in candidates if f"openrouter/{row['id']}" in models
            ]
        assert candidates, f"no eligible live tool model for {provider}"
        model = min(
            candidates,
            key=lambda row: (
                row["input_price"] + row["output_price"],
                -(row["context_length"] or 0),
                row["id"],
            ),
        )
        response = gateway.post(
            "/chat/completions",
            json={
                "model": model["id"],
                "messages": [
                    {
                        "role": "user",
                        "content": "Call record_canary with marker twt-ok.",
                    }
                ],
                "tools": [{"type": "function", "function": TOOL}],
                "tool_choice": {
                    "type": "function",
                    "function": {"name": TOOL["name"]},
                },
                limit: 512,
            },
        )
        trace = response.headers["X-Trace-Id"]
        result = gateway.post("/receipts", json={"trace_ids": [trace]})
        result.raise_for_status()
        (receipt,) = result.json()["receipts"]
    print(
        f"{model['id']}: HTTP {response.status_code}, trace {trace}, USD {receipt['cost_usd']}, "
        f"upstream attempts {receipt['upstream_attempts']}"
    )
    assert receipt["trace_id"] == trace
    assert receipt["session_id"] == session
    assert receipt["http_status"] == response.status_code == 200
    assert receipt["provider"] == provider and receipt["model"] == model["model_id"]
    assert receipt["upstream_attempts"] == 1 and receipt["cost_complete"]
    assert 0 <= receipt["cost_usd"] <= float(ceiling)
    if provider == "openai":
        assert receipt["cost_usd"] > 0
    (choice,) = response.json()["choices"]
    (call,) = choice["message"]["tool_calls"]
    assert call["function"]["name"] == TOOL["name"]
    assert json.loads(call["function"]["arguments"]) == {"marker": "twt-ok"}
