import json
import os
from uuid import uuid4

import httpx
import pytest

MODEL = "nebius/zai-org/GLM-5.3-Flash"
BODY = {
    "model": MODEL,
    "messages": [{"role": "user", "content": "Reply with exactly OK."}],
    "max_tokens": 256,
}


@pytest.fixture
def canary():
    port = os.environ.get("TWT_BUDGET_CANARY_PORT")
    if not port:
        pytest.skip("set TWT_BUDGET_CANARY_PORT to a separate budget canary")
    with httpx.Client(
        base_url=f"http://127.0.0.1:{int(port)}/v1",
        timeout=60,
        trust_env=False,
    ) as client:
        yield client


def send(canary, session, *, model=MODEL, ceiling="0.01"):
    response = canary.post(
        "/chat/completions",
        json={**BODY, "model": model},
        headers={"X-Session-Id": session, "X-Max-Cost-Usd": ceiling},
    )
    trace_id = response.headers["X-Trace-Id"]
    result = canary.post("/receipts", json={"trace_ids": [trace_id]})
    result.raise_for_status()
    (receipt,) = result.json()["receipts"]
    assert receipt["trace_id"] == trace_id
    assert receipt["session_id"] == session
    assert receipt["http_status"] == response.status_code
    return response, receipt


def rejection(canary, session, status, error_type, reason, **kwargs):
    response, receipt = send(canary, session, **kwargs)
    assert response.status_code == status
    error = response.json()["error"]
    assert receipt["error_type"] == error["type"] == error_type
    assert receipt["reason"] == error["message"]
    assert reason in receipt["reason"]
    assert receipt["upstream_attempts"] == 0
    assert receipt["provider"] is None and receipt["model"] is None
    return receipt


def test_live_budget_rejection_receipts(canary, tmp_path):
    session = f"budget-canary-{uuid4()}"
    response, seed = send(canary, session)
    assert response.status_code == 200
    assert seed["upstream_attempts"] == 1
    assert seed["cost_complete"] and 0 < seed["cost_usd"] <= 0.01
    receipts = {
        "seed": seed,
        "session": rejection(canary, session, 402, "session_cap_reached", "cap"),
        "ceiling": rejection(
            canary,
            f"budget-canary-{uuid4()}",
            503,
            "no_provider_available",
            "request cost ceiling",
            ceiling="0",
        ),
        "strong_ceiling": rejection(
            canary,
            f"budget-canary-{uuid4()}",
            503,
            "no_provider_available",
            "Request cost ceiling",
            model="route:strong",
            ceiling="0",
        ),
        "no_provider": rejection(
            canary,
            f"budget-canary-{uuid4()}",
            503,
            "no_provider_available",
            "No provider available",
            model="nebius/twt-canary-nonexistent-model",
        ),
    }
    (tmp_path / "receipts.json").write_text(json.dumps(receipts), encoding="utf-8")


def test_live_exhausted_session_receipt(canary, tmp_path):
    session = os.environ.get("TWT_BUDGET_CANARY_EXHAUSTED_SESSION")
    if not session:
        pytest.skip("restart the budget canary at the seed receipt's recorded spend")
    receipt = rejection(
        canary,
        session,
        402,
        "session_cap_reached",
        "cap",
        model="nebius/twt-canary-nonexistent-model",
    )
    assert receipt["cost_complete"] and receipt["cost_usd"] == 0
    (tmp_path / "receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
