import json
import os
from uuid import uuid4

import httpx
import pytest


def test_live_curated_routes():
    port = os.environ.get("TWT_CANARY_PORT")
    if not port:
        pytest.skip("set TWT_CANARY_PORT to an isolated, synced TwT gateway")
    session = f"twt-routing-canary-{uuid4()}"
    print(f"Canary session: {session}")
    with httpx.Client(
        base_url=f"http://127.0.0.1:{int(port)}/v1",
        headers={"X-Session-Id": session, "X-Max-Cost-Usd": "0.01"},
        timeout=150,
        trust_env=False,
    ) as client:
        for route in ("route:coding", "route:strong", "route:fast", "route:default"):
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
                                "$defs": {
                                    "Marker": {"type": "string", "enum": ["twt-ok"]}
                                },
                            },
                        },
                    }
                ]
                body["tool_choice"] = {
                    "type": "function",
                    "function": {"name": "record_canary"},
                }
            response = client.post("/chat/completions", json=body)
            payload = response.json()
            trace = response.headers.get("X-Trace-Id")
            provider = response.headers.get("X-Provider-Used")
            cost = response.headers.get("X-Cost-Usd")
            print(
                f"{route}: HTTP {response.status_code}, {provider}/{payload.get('model')}, "
                f"X-Cost-Usd={cost}, trace={trace}"
            )
            assert response.status_code == 200, payload.get("error")
            assert trace and provider not in (None, "none") and payload.get("model")
            assert cost is not None and 0 <= float(cost) <= 0.01
            message = payload["choices"][0]["message"]
            if route == "route:coding":
                (call,) = message["tool_calls"]
                assert call["function"]["name"] == "record_canary"
                assert json.loads(call["function"]["arguments"]) == {"marker": "twt-ok"}
            else:
                assert message["content"].strip() == "OK"
