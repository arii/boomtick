"""Catalog freshness and provenance boundary (#1632).

Selectable rows must come from a live listing inside the freshness window.
Checked-in rows for discovery-blocked providers are stored for visibility
but never selectable, and a retained cache ages out instead of serving
stale model IDs and prices forever.
"""

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from twt import catalog, gateway
from twt.catalog import OPENROUTER_URL, PRICE_URL, catalog_models, normalize, sync

FAKE = {
    "id": "fake",
    "base_url": "https://fake.test/v1",
    "key_env": "FAKE_KEY",
    "map_prefix": "fake",
    "strict": True,
    "trains_on_free_tier": False,
    "models": {},
}


def run_sync(store, handler, configuration):
    async def scenario():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await sync(store, client, configuration)

    return asyncio.run(scenario())


def handler_with(listing):
    def handler(request):
        if str(request.url) == PRICE_URL:
            return httpx.Response(200, json={})
        if str(request.url) == OPENROUTER_URL:
            return httpx.Response(200, json={"data": []})
        if listing is None:
            return httpx.Response(500)
        return httpx.Response(200, json={"data": [{"id": m} for m in listing]})

    return handler


def selectable_ids(store, configuration):
    return {m["id"] for m in catalog_models(store, configuration)}


def test_sync_addition_and_removal_need_no_source_edit(store, monkeypatch):
    monkeypatch.setenv("FAKE_KEY", "test-only-placeholder")
    messages = run_sync(store, handler_with(["alpha"]), [FAKE])
    assert "fake: synced 1 models" in messages
    assert selectable_ids(store, [FAKE]) == {"alpha"}

    run_sync(store, handler_with(["alpha", "beta"]), [FAKE])
    assert selectable_ids(store, [FAKE]) == {"alpha", "beta"}

    run_sync(store, handler_with(["beta"]), [FAKE])
    assert selectable_ids(store, [FAKE]) == {"beta"}


def test_listing_failure_retains_cache_only_until_it_ages_out(store, monkeypatch):
    monkeypatch.setenv("FAKE_KEY", "test-only-placeholder")
    run_sync(store, handler_with(["alpha"]), [FAKE])
    assert selectable_ids(store, [FAKE]) == {"alpha"}

    messages = run_sync(store, handler_with(None), [FAKE])
    assert any("FAILED model listing" in m for m in messages)
    assert selectable_ids(store, [FAKE]) == {"alpha"}  # still fresh

    stale = (datetime.now(UTC) - timedelta(hours=25)).isoformat()
    store.replace_models("fake", [{**m, "synced_at": stale} for m in store.models()])
    assert selectable_ids(store, [FAKE]) == set()  # aged out, not served stale


def test_unstamped_rows_are_not_selectable(store):
    store.db.execute(
        "INSERT INTO models VALUES (?, ?, ?)",
        ("fake", "alpha", '{"provider": "fake", "id": "alpha", "chat": true}'),
    )
    store.db.commit()
    assert selectable_ids(store, [FAKE]) == set()


def test_discovery_blocked_rows_are_stored_but_not_selectable(store, monkeypatch):
    monkeypatch.setenv("FAKE_KEY", "test-only-placeholder")
    blocked = {
        **FAKE,
        "discovery_blocked": "listing path not verified",
        "models": {"seeded": {}},
    }
    messages = run_sync(store, handler_with(["alpha"]), [blocked])
    assert any(
        "UNVERIFIED checked-in model list" in m and "not selectable" in m
        for m in messages
    )
    rows = [m for m in store.models() if m["provider"] == "fake"]
    assert [m["id"] for m in rows] == ["seeded"]
    assert rows[0]["listed"] is False
    assert "checked-in" in rows[0]["synced_source"]
    assert selectable_ids(store, [blocked]) == set()


def test_normalize_marks_checked_in_provenance():
    row = normalize(FAKE, {"id": "seeded"}, {}, {}, listed=False)
    assert row["listed"] is False
    assert "checked-in" in row["synced_source"]
    listed_row = normalize(FAKE, {"id": "alpha"}, {}, {})
    assert listed_row["listed"] is True
    assert listed_row["synced_source"].endswith("/models")


@pytest.mark.parametrize("broken", ["listing", "price source"])
def test_refresh_retries_a_failed_sync_and_keeps_the_last_good_rows(
    store, monkeypatch, caplog, broken
):
    monkeypatch.setenv("FAKE_KEY", "test-only-placeholder")
    run_sync(store, handler_with(["alpha"]), [FAKE])

    def price_source_down(request):
        return httpx.Response(503)

    failure = handler_with(None) if broken == "listing" else price_source_down
    handlers = iter([failure, handler_with(["beta"])])

    async def one_sync(store):
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(next(handlers))
        ) as client:
            return await sync(store, client, [FAKE])

    waits = []

    async def sleep(seconds):
        waits.append((seconds, selectable_ids(store, [FAKE])))
        if len(waits) == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(catalog, "sync", one_sync)
    monkeypatch.setattr(catalog.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(catalog.refresh_catalog(store))

    assert waits == [
        (catalog.CATALOG_RETRY_SECONDS, {"alpha"}),
        (catalog.CATALOG_REFRESH_SECONDS, {"beta"}),
    ]
    assert catalog.CATALOG_REFRESH_SECONDS < catalog.CATALOG_FRESH_SECONDS
    assert "Catalog sync failed" in caplog.text


def test_only_a_gateway_that_owns_its_catalog_refreshes_it(store, monkeypatch):
    started = []

    async def refresh(store):
        started.append(store)
        await asyncio.Event().wait()

    monkeypatch.setattr(gateway, "refresh_catalog", refresh)
    with TestClient(gateway.create_app(store, configuration=[])) as client:
        client.get("/v1/models")
    assert started == []
    with TestClient(gateway.create_app(store)) as client:
        assert client.get("/v1/models").status_code == 200
    assert started == [store]
