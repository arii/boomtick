"""Verified credit offers feeding routing (#1631).

A recorded balance may only influence selection while its verification is
fresh and unexpired; reservations keep concurrent traces from spending the
same balance twice, and settled attempt costs draw the balance down.
"""

import asyncio
import json
import sqlite3
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from test_gateway import REQUEST, reply, run, setup
from twt import cli
from twt.catalog import catalog_models
from twt.gateway import Gateway, create_app
from twt.store import Store

NOW = datetime(2026, 12, 17, tzinfo=UTC)
FRESH = (NOW - timedelta(hours=1)).isoformat()
STALE = (NOW - timedelta(hours=25)).isoformat()
FUTURE = (NOW + timedelta(days=30)).isoformat()
PAST = (NOW - timedelta(days=1)).isoformat()
# Gateway paths read the real clock, so their offers are stamped relative to it.
REAL_FRESH = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
REAL_STALE = (datetime.now(UTC) - timedelta(hours=25)).isoformat()
REAL_FUTURE = (datetime.now(UTC) + timedelta(days=30)).isoformat()
REAL_PAST = (datetime.now(UTC) - timedelta(days=1)).isoformat()


def offer(
    store, provider="p0", balance=1000.0, verified=FRESH, expires=FUTURE, models=None
):
    store.set_credit_offer(
        provider, balance, expires, verified, models=models, source="test"
    )


# -- store: freshness, expiry, remaining, reservations -----------------------


def test_offer_is_only_returned_while_fresh_and_unexpired(store):
    offer(store)
    found = store.credit_offer("p0", NOW.isoformat())
    assert found["balance_usd"] == 1000.0
    assert found["source"] == "test"

    offer(store, verified=STALE)
    assert store.credit_offer("p0", NOW.isoformat()) is None

    offer(store, expires=PAST)
    assert store.credit_offer("p0", NOW.isoformat()) is None

    assert store.credit_offer("nobody", NOW.isoformat()) is None


def test_offer_rejects_bad_records(store):
    with pytest.raises(ValueError):
        store.set_credit_offer("p0", -1, FUTURE, FRESH)
    with pytest.raises(ValueError):
        store.set_credit_offer("p0", 1, "not-a-date", FRESH)
    with pytest.raises(ValueError):
        store.set_credit_offer("p0", 1, FUTURE, FRESH, models="chat")


def test_reservations_cannot_double_spend_and_expire(store):
    offer(store, balance=0.10)
    at = NOW.isoformat()
    assert store.credit_remaining("p0", at) == pytest.approx(0.10)
    assert store.reserve_credit("t1", "p0", 0.08, at)
    assert store.credit_remaining("p0", at) == pytest.approx(0.02)
    assert not store.reserve_credit("t2", "p0", 0.08, at)
    # An hour later the first hold no longer pins the balance.
    later = (NOW + timedelta(hours=2)).isoformat()
    assert store.credit_remaining("p0", later) == pytest.approx(0.10)
    assert store.reserve_credit("t2", "p0", 0.08, later)


def test_settlement_draws_the_balance_down_once(store):
    offer(store, balance=100.0)
    assert store.reserve_credit("t1", "p0", 3.0, NOW.isoformat())
    store._settle_credit_spend(
        {
            "trace_id": "t1",
            "timestamp": NOW.isoformat(),
            "attempts": [
                {"provider": "p0", "model": "chat", "credit": True, "cost_usd": 0.05}
            ],
        }
    )
    # Reservation released, actual cost settled: no double counting.
    assert store.credit_remaining("p0", NOW.isoformat()) == pytest.approx(99.95)


# -- gateway selection --------------------------------------------------------


def pricier_second_provider(store):
    store.replace_models(
        "p1",
        [
            {
                "id": "chat",
                "provider": "p1",
                "chat": True,
                "free": False,
                "tools": True,
                "json": True,
                "json_schema": True,
                "input_price": 0.01,
                "output_price": 0.02,
                "context_length": 100000,
                "rpm": 30,
                "daily": None,
            }
        ],
    )


def choose(store, configuration):
    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=reply()))
        ) as client:
            gateway = Gateway(store, client, configuration)
            choice, _, _, _ = gateway.select_strong(
                catalog_models(store, configuration),
                {
                    "model": "route:coding",
                    "messages": [{"role": "user", "content": "hello"}],
                    "max_tokens": 256,
                },
                "standard",
                None,
                None,
            )
            return choice

    return asyncio.run(scenario())


def test_fresh_offer_moves_selection_to_the_covered_provider(store, monkeypatch):
    configuration = setup(store, monkeypatch, count=2)
    pricier_second_provider(store)
    choice, _ = choose(store, configuration)
    assert choice["id"] == "p0"  # cheaper wins without credit

    offer(store, provider="p1", verified=REAL_FRESH, expires=REAL_FUTURE)
    choice, _ = choose(store, configuration)
    assert choice["id"] == "p1"  # credit-covered beats cheaper


def test_stale_expired_scoped_and_small_offers_do_not_move_selection(
    store, monkeypatch
):
    configuration = setup(store, monkeypatch, count=2)
    pricier_second_provider(store)

    offer(store, provider="p1", verified=REAL_STALE, expires=REAL_FUTURE)
    assert choose(store, configuration)[0]["id"] == "p0"

    offer(store, provider="p1", verified=REAL_FRESH, expires=REAL_PAST)
    assert choose(store, configuration)[0]["id"] == "p0"

    offer(
        store,
        provider="p1",
        verified=REAL_FRESH,
        expires=REAL_FUTURE,
        models=["some-other-model"],
    )
    assert choose(store, configuration)[0]["id"] == "p0"

    offer(
        store, provider="p1", balance=0.01, verified=REAL_FRESH, expires=REAL_FUTURE
    )  # below the attempt bound
    assert choose(store, configuration)[0]["id"] == "p0"

    store.set_credit_offer("p1", 1000, None, REAL_FRESH, unit="credits")
    assert choose(store, configuration)[0]["id"] == "p0"
    store.set_credit_offer("p1", 1000, None, REAL_FRESH)
    assert choose(store, configuration)[0]["id"] == "p0"


# -- dispatch, receipts, quote -------------------------------------------------


def test_covered_dispatch_reports_the_offer_and_settles_actual_cost(store, monkeypatch):
    configuration = setup(store, monkeypatch, count=1)
    offer(store, provider="p0", verified=REAL_FRESH, expires=REAL_FUTURE)
    _, status, headers = run(
        store,
        configuration,
        lambda _: httpx.Response(200, json=reply()),
        body={**REQUEST, "max_tokens": 256},
    )
    assert status == 200
    assert headers["X-Credit-Offer"] == "p0"
    # reply() usage is 10 prompt + 20 completion at 0.001/0.002: $0.05 settled.
    assert store.credit_remaining("p0") == pytest.approx(999.95)

    run(
        store,
        configuration,
        lambda _: httpx.Response(200, json=reply()),
        body={**REQUEST, "max_tokens": 256},
    )
    assert store.credit_remaining("p0") == pytest.approx(999.90)


def test_weak_path_prefers_the_credit_covered_provider(store, monkeypatch):
    configuration = setup(store, monkeypatch, count=2)
    pricier_second_provider(store)
    body = {**REQUEST, "max_tokens": 256}
    handler = lambda _: httpx.Response(200, json=reply())  # noqa: E731

    _, status, headers = run(store, configuration, handler, body=body)
    assert status == 200
    assert headers["X-Provider-Used"] == "p0"  # cheaper wins without credit

    offer(store, provider="p1", verified=REAL_FRESH, expires=REAL_FUTURE)
    _, status, headers = run(store, configuration, handler, body=body)
    assert status == 200
    assert headers["X-Provider-Used"] == "p1"  # credit-covered beats cheaper
    assert headers["X-Credit-Offer"] == "p1"


def test_weak_path_ignores_a_stale_offer(store, monkeypatch):
    configuration = setup(store, monkeypatch, count=2)
    pricier_second_provider(store)
    offer(store, provider="p1", verified=REAL_STALE, expires=REAL_FUTURE)
    _, status, headers = run(
        store,
        configuration,
        lambda _: httpx.Response(200, json=reply()),
        body={**REQUEST, "max_tokens": 256},
    )
    assert status == 200
    assert headers["X-Provider-Used"] == "p0"
    assert "X-Credit-Offer" not in headers


def test_uncovered_dispatch_has_no_credit_header(store, monkeypatch):
    configuration = setup(store, monkeypatch, count=1)
    _, status, headers = run(
        store, configuration, lambda _: httpx.Response(200, json=reply())
    )
    assert status == 200
    assert "X-Credit-Offer" not in headers


def quote(configuration, store, ceiling):
    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(
                app=create_app(store, configuration=configuration)
            ),
            base_url="http://localhost",
        ) as client:
            response = await client.post(
                "/v1/chat/completions/quote",
                headers={"X-Max-Cost-Usd": str(ceiling)},
                json={
                    "model": "route:coding",
                    "messages": [{"role": "user", "content": "hello"}],
                    "max_tokens": 256,
                },
            )
            return response.json()

    return asyncio.run(scenario())


def test_quote_uses_the_same_effective_cost_as_dispatch(store, monkeypatch):
    configuration = setup(store, monkeypatch, count=1)
    uncovered = quote(configuration, store, 100)
    assert uncovered["fits"] is True
    assert uncovered["cost_upper_bound_usd"] > 0

    offer(store, provider="p0", verified=REAL_FRESH, expires=REAL_FUTURE)
    covered = quote(configuration, store, 100)
    assert covered == {"fits": True, "cost_upper_bound_usd": 0.0}

    # Hard caps still use the nominal bound: a zero caller ceiling is
    # refused even when credit would cover the attempt.
    assert quote(configuration, store, 0)["fits"] is False


# -- CLI recording --------------------------------------------------------------


def test_record_writes_offers_and_reports_remaining(store, tmp_path, capsys):
    config = tmp_path / "credits.json"
    config.write_text(
        json.dumps({"openai": {"balance_usd": 25, "expires_on": "2999-01-01"}}),
        encoding="utf-8",
    )
    cli.main(
        [
            "--db",
            str(store.path),
            "credits",
            "--config",
            str(config),
            "--record",
            "--source",
            "test-harness",
        ]
    )
    out = capsys.readouterr().out
    assert "openai" in out and "Fresh" in out and "test-harness" in out
    recorded = store.credit_offer("openai")
    assert recorded["balance_usd"] == 25.0
    assert recorded["source"] == "test-harness"


def test_record_rejects_partial_entries(store, tmp_path):
    config = tmp_path / "credits.json"
    config.write_text(json.dumps({"openai": {"balance_usd": 25}}), encoding="utf-8")
    with pytest.raises(SystemExit):
        cli.main(
            ["--db", str(store.path), "credits", "--config", str(config), "--record"]
        )


def credits_request(store, configuration=None, origin=None, method="GET"):
    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _: pytest.fail("credits read must not dispatch upstream")
            )
        ) as upstream:
            app = create_app(store, upstream, configuration or [])
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://localhost"
            ) as api:
                headers = {"Origin": origin} if origin is not None else {}
                return await api.request(method, "/v1/credits", headers=headers)

    return asyncio.run(scenario())


def test_credits_endpoint_preserves_native_units_and_excludes_credentials(
    store, monkeypatch
):
    configuration = setup(store, monkeypatch, count=1)
    offer(store, provider="p0", balance=100, verified=REAL_FRESH, expires=REAL_FUTURE)
    assert store.reserve_credit("held", "p0", 5)
    store.set_credit_offer(
        "p1",
        250,
        None,
        REAL_FRESH,
        source="native-source",
        unit="credits",
    )

    response = credits_request(store, configuration, "http://127.0.0.1:8000")

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {
        "credits": [
            {
                "provider": "p0",
                "source": "test",
                "remaining": 95.0,
                "unit": "USD",
                "expires_at": REAL_FUTURE,
                "verified_at": REAL_FRESH,
            },
            {
                "provider": "p1",
                "source": "native-source",
                "remaining": 250.0,
                "unit": "credits",
                "expires_at": None,
                "verified_at": REAL_FRESH,
            },
        ]
    }
    serialized = response.text
    assert "test-only-placeholder" not in serialized
    assert "TEST_KEY_0" not in serialized
    assert "balance_usd" not in serialized
    assert "models" not in serialized


def test_credits_endpoint_distinguishes_empty_and_expired_states(store):
    empty = credits_request(store)
    assert empty.status_code == 200
    assert empty.json() == {"credits": []}

    offer(store, balance=20, verified=REAL_FRESH, expires=REAL_PAST)
    expired = credits_request(store)
    assert expired.status_code == 200
    assert expired.json()["credits"] == [
        {
            "provider": "p0",
            "source": "test",
            "remaining": 20.0,
            "unit": "USD",
            "expires_at": REAL_PAST,
            "verified_at": REAL_FRESH,
        }
    ]


def test_credits_endpoint_enforces_loopback_and_is_read_only(store):
    for origin in (None, "http://localhost:8000", "http://[::1]:8000"):
        assert credits_request(store, origin=origin).status_code == 200
    for origin in ("https://example.com", "http://localhost.example.com"):
        response = credits_request(store, origin=origin)
        assert response.status_code == 403
        assert response.json() == {
            "error": {"message": "Only loopback origins are allowed"}
        }
    assert credits_request(store, method="POST").status_code == 405


def test_credits_endpoint_reads_migrated_legacy_offers(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    db = sqlite3.connect(path)
    db.execute(
        """CREATE TABLE credit_offers (
        provider TEXT PRIMARY KEY, balance_usd REAL NOT NULL,
        expires_at TEXT NOT NULL, verified_at TEXT NOT NULL,
        models TEXT, source TEXT NOT NULL)"""
    )
    db.execute(
        "INSERT INTO credit_offers VALUES (?, ?, ?, ?, ?, ?)",
        ("legacy", 42.5, REAL_FUTURE, REAL_FRESH, None, "legacy-source"),
    )
    db.commit()
    db.close()
    storage = Store(path)
    try:
        response = credits_request(storage)
        assert response.status_code == 200
        assert response.json()["credits"] == [
            {
                "provider": "legacy",
                "source": "legacy-source",
                "remaining": 42.5,
                "unit": "USD",
                "expires_at": REAL_FUTURE,
                "verified_at": REAL_FRESH,
            }
        ]
    finally:
        storage.close()
