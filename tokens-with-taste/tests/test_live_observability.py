import os
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest

ROUTES = ("route:coding", "route:strong", "route:fast", "route:default")


def test_live_observability_window_and_latest_routes():
    socket = os.environ.get("TWT_OBSERVABILITY_CANARY_SOCKET")
    if not socket:
        pytest.skip("set TWT_OBSERVABILITY_CANARY_SOCKET to an isolated real gateway")
    session = f"observability-canary-{uuid4()}"
    with httpx.Client(
        base_url="http://localhost/v1",
        transport=httpx.HTTPTransport(uds=socket, trust_env=False),
        headers={"X-Session-Id": session, "X-Max-Cost-Usd": "0.01"},
        timeout=150,
        trust_env=False,
    ) as client:
        since = datetime.now(UTC).isoformat()
        known = []
        for route in ROUTES:
            response = client.post(
                "/chat/completions",
                json={
                    "model": route,
                    "messages": [{"role": "user", "content": "Reply with exactly OK."}],
                    "max_tokens": 256,
                    "temperature": 0,
                },
            )
            assert response.status_code == 200, (route, response.status_code)
            known.append(response.headers["X-Trace-Id"])
        rejected = client.post(
            "/chat/completions",
            headers={"X-Max-Cost-Usd": "0"},
            json={
                "model": "route:coding",
                "messages": [{"role": "user", "content": "Reply with exactly OK."}],
                "max_tokens": 4096,
            },
        )
        assert rejected.status_code == 503
        rejection = rejected.headers["X-Trace-Id"]
        window = {"since": since, "until": datetime.now(UTC).isoformat()}
        response = client.get("/observability", params=window)
        response.raise_for_status()
        assert response.headers["cache-control"] == "no-store"
        report = response.json()
        assert {r["trace_id"] for r in report["receipts"]} == {*known, rejection}
        assert report["receipts"][0]["trace_id"] == rejection
        (rejected_receipt,) = report["rejections"]
        assert rejected_receipt["trace_id"] == rejection
        assert rejected_receipt["upstream_attempts"] == 0
        assert rejected_receipt["error_type"] == "no_provider_available"
        assert "cost ceiling" in rejected_receipt["reason"]
        assert all(
            {"request", "response", "session_id"}.isdisjoint(receipt)
            for receipt in report["receipts"]
        )

        response = client.post("/receipts", json={"trace_ids": known})
        response.raise_for_status()
        receipts = {r["trace_id"]: r for r in response.json()["receipts"]}
        for route, trace_id in zip(ROUTES, known, strict=True):
            entry = report["routes"][route]
            if route == "route:coding":
                assert entry["trace_id"] == rejection
                assert entry["http_status"] == 503
            else:
                assert entry["trace_id"] == trace_id
                assert entry["http_status"] == 200
                assert entry["model"] == receipts[trace_id]["model"]
        assert any(r["cost_usd"] > 0 for r in receipts.values())
        assert sum(
            r["settled_cost_usd"] for r in report["spend_by_provider"]
        ) == pytest.approx(sum(r["cost_usd"] for r in receipts.values()))

        limited = client.get("/observability", params={**window, "limit": 1})
        limited.raise_for_status()
        assert len(limited.json()["receipts"]) == 1
        assert limited.json()["spend_by_provider"] == report["spend_by_provider"]
        empty = client.get(
            "/observability",
            params={
                **window,
                "since": window["until"],
                "until": datetime.now(UTC).isoformat(),
            },
        )
        empty.raise_for_status()
        assert empty.json()["receipts"] == empty.json()["spend_by_provider"] == []
        assert empty.json()["routes"] == report["routes"]
        assert (
            client.get(
                "/observability", params={**window, "since": window["until"]}
            ).status_code
            == 400
        )
        assert (
            client.get(
                "/observability",
                params=window,
                headers={"Origin": "https://example.com"},
            ).status_code
            == 403
        )
        print("Live route traces:", *known, "rejection:", rejection)
