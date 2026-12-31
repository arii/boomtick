import json
import math
import os
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

OPENAI_DAY_CAP_USD = 4.0
OPENAI_DAY_ZONE = ZoneInfo("America/Los_Angeles")

# A recorded credit balance is only trusted for routing while its verification
# is this fresh, and a credit reservation is only held against the balance for
# this long (a trace that never settles cannot pin the balance forever).
CREDIT_FRESH_SECONDS = 24 * 3600
CREDIT_RESERVATION_SECONDS = 3600
CREDIT_OFFERS_SCHEMA = """
    CREATE TABLE IF NOT EXISTS credit_offers (
        provider TEXT PRIMARY KEY, balance REAL NOT NULL, unit TEXT NOT NULL,
        expires_at TEXT, verified_at TEXT NOT NULL,
        models TEXT, source TEXT NOT NULL);
"""


def now():
    return datetime.now(UTC).isoformat()


class Store:
    def __init__(self, path=None):
        self.path = Path(
            path or os.environ.get("TWT_DB", "~/.local/share/twt/catalog.sqlite3")
        ).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(f"""
            CREATE TABLE IF NOT EXISTS models (
                provider TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL,
                PRIMARY KEY(provider, id));
            CREATE TABLE IF NOT EXISTS retired_models (
                provider TEXT NOT NULL, id TEXT NOT NULL, retired_at TEXT NOT NULL,
                PRIMARY KEY(provider, id));
            CREATE TABLE IF NOT EXISTS provider_cooldowns (
                provider TEXT PRIMARY KEY, rejected_at REAL NOT NULL,
                retry_at REAL NOT NULL, reason TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS model_cooldowns (
                provider TEXT NOT NULL, model TEXT NOT NULL,
                retry_at REAL NOT NULL, reason TEXT NOT NULL, wait INTEGER NOT NULL,
                PRIMARY KEY(provider, model));
            CREATE TABLE IF NOT EXISTS model_failures (
                provider TEXT NOT NULL, model TEXT NOT NULL,
                consecutive INTEGER NOT NULL, PRIMARY KEY(provider, model));
            CREATE TABLE IF NOT EXISTS traces (
                id TEXT PRIMARY KEY, timestamp TEXT NOT NULL, data TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS traces_timestamp ON traces(timestamp);
            CREATE INDEX IF NOT EXISTS traces_route_timestamp
                ON traces(json_extract(data, '$.route'), timestamp DESC);
            CREATE TABLE IF NOT EXISTS task_outcomes (
                trace_id TEXT PRIMARY KEY, task TEXT NOT NULL, provider TEXT NOT NULL,
                model TEXT NOT NULL, success INTEGER NOT NULL);
            CREATE INDEX IF NOT EXISTS task_outcomes_task ON task_outcomes(task);
            CREATE TABLE IF NOT EXISTS trace_reservations (id TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS daily_reservations (
                day TEXT NOT NULL, trace_id TEXT NOT NULL, cost REAL NOT NULL,
                PRIMARY KEY(day, trace_id));
            CREATE INDEX IF NOT EXISTS daily_reservations_trace
                ON daily_reservations(trace_id);
            CREATE TABLE IF NOT EXISTS openai_reservations (
                day TEXT NOT NULL, trace_id TEXT NOT NULL, cost REAL NOT NULL,
                attempts INTEGER NOT NULL, PRIMARY KEY(day, trace_id));
            CREATE INDEX IF NOT EXISTS openai_reservations_trace
                ON openai_reservations(trace_id);
            CREATE TABLE IF NOT EXISTS attempts (
                trace_id TEXT NOT NULL, ordinal INTEGER NOT NULL, data TEXT NOT NULL,
                PRIMARY KEY(trace_id, ordinal));
            CREATE TABLE IF NOT EXISTS tool_calls (
                session TEXT NOT NULL, signature TEXT NOT NULL,
                PRIMARY KEY(session, signature));
            {CREDIT_OFFERS_SCHEMA}
            CREATE TABLE IF NOT EXISTS credit_reservations (
                trace_id TEXT NOT NULL, provider TEXT NOT NULL,
                cost REAL NOT NULL, reserved_at TEXT NOT NULL,
                PRIMARY KEY(trace_id, provider));
            CREATE TABLE IF NOT EXISTS credit_spend (
                trace_id TEXT NOT NULL, provider TEXT NOT NULL,
                cost REAL NOT NULL, settled_at TEXT NOT NULL,
                PRIMARY KEY(trace_id, provider));
            DELETE FROM models WHERE id LIKE '%:batch';
        """)
        credit_columns = {
            row["name"] for row in self.db.execute("PRAGMA table_info(credit_offers)")
        }
        if "balance_usd" in credit_columns:
            with self.db:
                self.db.execute(
                    "ALTER TABLE credit_offers RENAME TO credit_offers_legacy"
                )
                self.db.execute(CREDIT_OFFERS_SCHEMA)
                self.db.execute(
                    """INSERT INTO credit_offers
                    SELECT provider, balance_usd, 'USD', expires_at, verified_at,
                        models, source FROM credit_offers_legacy"""
                )
                self.db.execute("DROP TABLE credit_offers_legacy")
        self.db.commit()
        self._backfill_daily_spend()
        self._backfill_openai_spend()
        self._backfill_session_spend()
        os.chmod(self.path, 0o600)

    def replace_models(self, provider, models):
        # Every catalog row carries the time it was written; eligibility
        # treats an unstamped or old row as stale (see catalog._selectable).
        stamped = [{**m, "synced_at": m.get("synced_at") or now()} for m in models]
        with self.db:
            self.db.execute("DELETE FROM models WHERE provider=?", (provider,))
            self.db.executemany(
                "INSERT INTO models VALUES (?, ?, ?)",
                [(provider, m["id"], json.dumps(m)) for m in stamped],
            )

    def provider_cooldown(self, provider, current):
        return self.db.execute(
            "SELECT reason, retry_at FROM provider_cooldowns WHERE provider=? AND retry_at>?",
            (provider, current),
        ).fetchone()

    def cool_provider(self, provider, rejected_at, retry_at, reason):
        with self.db:
            self.db.execute(
                """INSERT INTO provider_cooldowns VALUES (?, ?, ?, ?)
                ON CONFLICT(provider) DO UPDATE SET rejected_at=excluded.rejected_at,
                    retry_at=excluded.retry_at, reason=excluded.reason
                WHERE excluded.retry_at > provider_cooldowns.retry_at""",
                (provider, rejected_at, retry_at, reason),
            )

    def model_cooldown(self, provider, model, current=None):
        return self.db.execute(
            """SELECT retry_at, reason, wait FROM model_cooldowns
            WHERE provider=? AND model=? AND retry_at>?""",
            (provider, model, time.time() if current is None else current),
        ).fetchone()

    def record_model_failure(self, provider, model, current, delay, reason, wait=False):
        with self.db:
            (count,) = self.db.execute(
                """INSERT INTO model_failures VALUES (?, ?, 1)
                ON CONFLICT(provider, model) DO UPDATE SET consecutive=consecutive+1
                RETURNING consecutive""",
                (provider, model),
            ).fetchone()
            backoff = max(delay if not wait else 0, 60) * 2 ** min(count - 1, 6)
            retry_at = current + max(delay, backoff)
            self._cool_model(provider, model, retry_at, reason, wait and count == 1)
        return retry_at

    def reset_model_failures(self, provider, model):
        with self.db:
            self.db.execute(
                "DELETE FROM model_failures WHERE provider=? AND model=?",
                (provider, model),
            )

    def cool_model(self, provider, model, retry_at, reason, wait):
        with self.db:
            self._cool_model(provider, model, retry_at, reason, wait)

    def _cool_model(self, provider, model, retry_at, reason, wait):
        self.db.execute(
            """INSERT INTO model_cooldowns VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(provider, model) DO UPDATE SET
                retry_at=excluded.retry_at, reason=excluded.reason, wait=excluded.wait
            WHERE excluded.retry_at > model_cooldowns.retry_at""",
            (provider, model, retry_at, reason, wait),
        )

    def retire_model(self, provider, model_id):
        """Record an upstream model retirement so syncs keep it out of the catalog."""
        with self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO retired_models VALUES (?, ?, ?)",
                (provider, model_id, now()),
            )
            self.db.execute(
                "DELETE FROM models WHERE provider=? AND id=?", (provider, model_id)
            )

    def retired_models(self, provider):
        return {
            r[0]
            for r in self.db.execute(
                "SELECT id FROM retired_models WHERE provider=?", (provider,)
            )
        }

    def unretire_models(self, provider, model_ids):
        with self.db:
            self.db.executemany(
                "DELETE FROM retired_models WHERE provider=? AND id=?",
                [(provider, i) for i in model_ids],
            )

    def models(self):
        return [
            json.loads(r[0])
            for r in self.db.execute(
                "SELECT data FROM models WHERE id NOT LIKE '%:batch' ORDER BY provider,id"
            )
        ]

    def reserve_trace(self, trace_id):
        with self.db:
            cursor = self.db.execute(
                "INSERT OR IGNORE INTO trace_reservations SELECT ? WHERE NOT EXISTS (SELECT 1 FROM traces WHERE id=?)",
                (trace_id, trace_id),
            )
            return cursor.rowcount == 1

    def release_trace(self, trace_id):
        with self.db:
            self.db.execute("DELETE FROM trace_reservations WHERE id=?", (trace_id,))
            self.db.execute(
                "DELETE FROM daily_reservations WHERE trace_id=?", (trace_id,)
            )
            self.db.execute(
                "DELETE FROM openai_reservations WHERE trace_id=?", (trace_id,)
            )
            self.db.execute("DELETE FROM session_spend WHERE trace_id=?", (trace_id,))

    def session_spend(self, session):
        return math.fsum(
            cost
            for (cost,) in self.db.execute(
                "SELECT cost FROM session_spend WHERE session=?", (session,)
            )
        )

    def reserve_attempt(
        self,
        trace_id,
        bound,
        *,
        session,
        session_cap,
        openai,
        daily_cap=None,
        daily_day=None,
    ):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if daily_cap is not None and (
                bound is None
                or not math.isfinite(bound)
                or math.fsum((self.daily_committed(daily_day), bound)) > daily_cap
            ):
                return "daily", None
            if session:
                spent = self.session_spend(session)
                if (
                    spent >= session_cap
                    or bound is None
                    or math.fsum((spent, bound)) > session_cap
                ):
                    return "session", None
            day = None
            if openai:
                if bound is None or bound <= 0:
                    return "openai", None
                day = datetime.now(OPENAI_DAY_ZONE).date().isoformat()
                cost, reserved, _, _ = self._openai_day_totals(day)
                if math.fsum((cost, reserved, bound)) > OPENAI_DAY_CAP_USD:
                    return "openai", None
                self.db.execute(
                    """INSERT INTO openai_reservations VALUES (?, ?, ?, 1)
                    ON CONFLICT(day, trace_id) DO UPDATE SET
                        cost = cost + excluded.cost, attempts = attempts + 1""",
                    (day, trace_id, bound),
                )
            if daily_cap is not None:
                self.db.execute(
                    """INSERT INTO daily_reservations VALUES (?, ?, ?)
                    ON CONFLICT(day, trace_id) DO UPDATE SET
                        cost = cost + excluded.cost""",
                    (daily_day, trace_id, bound),
                )
            if session and bound:
                self.db.execute(
                    """INSERT INTO session_spend VALUES (?, ?, ?)
                    ON CONFLICT(trace_id) DO UPDATE SET cost = cost + excluded.cost""",
                    (trace_id, session, bound),
                )
        return None, day

    def save_trace(self, trace):
        with self.db:
            self.db.execute(
                "INSERT INTO traces VALUES (?, ?, ?)",
                (trace["trace_id"], trace["timestamp"], json.dumps(trace)),
            )
            self.db.executemany(
                "INSERT INTO attempts VALUES (?, ?, ?)",
                [
                    (trace["trace_id"], i, json.dumps(a))
                    for i, a in enumerate(trace["attempts"])
                ],
            )
            self.db.execute(
                "DELETE FROM trace_reservations WHERE id=?", (trace["trace_id"],)
            )
            self._add_daily_spend(trace["timestamp"], trace["attempts"])
            self.db.execute(
                "DELETE FROM daily_reservations WHERE trace_id=?", (trace["trace_id"],)
            )
            self._add_openai_spend(
                trace["trace_id"], trace["timestamp"], trace["attempts"]
            )
            self._settle_session_spend(trace)
            self.db.execute(
                "DELETE FROM openai_reservations WHERE trace_id=?", (trace["trace_id"],)
            )
            self._settle_credit_spend(trace)

    def _backfill_session_spend(self):
        exists = (
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='session_spend'"
        )
        if self.db.execute(exists).fetchone():
            return
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute(exists).fetchone():
                return
            self.db.execute("""
                CREATE TABLE session_spend (
                    trace_id TEXT PRIMARY KEY, session TEXT NOT NULL, cost REAL NOT NULL)
            """)
            self.db.execute(
                "CREATE INDEX session_spend_session ON session_spend(session)"
            )
            for (data,) in self.db.execute("SELECT data FROM traces"):
                self._settle_session_spend(json.loads(data))

    def _settle_session_spend(self, trace):
        if not (session := trace.get("session_id")):
            return
        costs = []
        for attempt in trace["attempts"]:
            if not attempt["called"]:
                continue
            cost = attempt["cost_usd"]
            if cost is None:
                cost = attempt.get("cost_upper_bound_usd")
            if type(cost) not in (int, float) or not math.isfinite(cost) or cost < 0:
                cost = math.inf
            costs.append(cost)
        if costs:
            self.db.execute(
                """INSERT INTO session_spend VALUES (?, ?, ?)
                ON CONFLICT(trace_id) DO UPDATE SET cost = excluded.cost""",
                (trace["trace_id"], session, math.fsum(costs)),
            )

    def _backfill_openai_spend(self):
        exists = (
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='openai_daily'"
        )
        if self.db.execute(exists).fetchone():
            return
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute(exists).fetchone():
                return
            self.db.execute("""
                CREATE TABLE openai_daily (
                    day TEXT PRIMARY KEY, cost REAL NOT NULL, unproven INTEGER NOT NULL)
            """)
            self.db.execute("""
                CREATE TABLE openai_trace_spend (
                    day TEXT NOT NULL, trace_id TEXT NOT NULL, cost REAL,
                    unproven INTEGER NOT NULL, PRIMARY KEY(day, trace_id))
            """)
            for trace_id, timestamp, data in self.db.execute(
                "SELECT id, timestamp, data FROM traces"
            ):
                self._add_openai_spend(
                    trace_id, timestamp, json.loads(data)["attempts"]
                )

    def _add_openai_spend(self, trace_id, timestamp, attempts):
        default_day = datetime.fromisoformat(timestamp).astimezone(OPENAI_DAY_ZONE)
        totals = {}
        for attempt in attempts:
            if not attempt["called"] or attempt.get("provider") != "openai":
                continue
            day = attempt.get("openai_day") or default_day.date().isoformat()
            cost, unproven = totals.get(day, (0.0, 0))
            value = attempt["cost_usd"]
            if value is None or value == 0:
                unproven += 1
                if value is None or not attempt.get("openai_day"):
                    value = attempt.get("cost_upper_bound_usd")
                    if value is None and not attempt.get("openai_day"):
                        value = attempt.get("list_price_cost_usd")
                        if value is None and attempt.get("http_status") in (
                            400,
                            401,
                            403,
                            404,
                            429,
                        ):
                            value = 0.0
            elif type(value) in (int, float) and f"{value:.4f}" == "0.0000":
                unproven += 1
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                cost = math.inf
            else:
                cost += value
            totals[day] = cost, unproven
        for day, (cost, unproven) in totals.items():
            self.db.execute(
                "INSERT INTO openai_trace_spend VALUES (?, ?, ?, ?)",
                (day, trace_id, cost, unproven),
            )
            self.db.execute(
                """INSERT INTO openai_daily VALUES (?, ?, ?)
                ON CONFLICT(day) DO UPDATE SET cost = cost + excluded.cost,
                    unproven = unproven + excluded.unproven""",
                (day, cost, unproven),
            )

    def _openai_day_totals(self, day):
        return self.db.execute(
            """SELECT
                COALESCE((SELECT cost FROM openai_daily WHERE day=:day), 0.0),
                COALESCE(SUM(cost), 0.0),
                COALESCE((SELECT unproven FROM openai_daily WHERE day=:day), 0),
                COALESCE(SUM(attempts), 0)
            FROM openai_reservations WHERE day=:day""",
            {"day": day},
        ).fetchone()

    def openai_spend_today(self, *, split=False):
        day = datetime.now(OPENAI_DAY_ZONE).date().isoformat()
        settled, reserved, unproven, pending = self._openai_day_totals(day)
        cost = math.fsum((settled, reserved))
        result = {
            "day": day,
            "cost_usd": cost if math.isfinite(cost) else None,
            "cap_usd": OPENAI_DAY_CAP_USD,
            "reserved_usd": reserved,
            "unproven_attempts": unproven + pending,
            "blocked": cost >= OPENAI_DAY_CAP_USD,
        }
        if split and result["blocked"]:
            result["traces"] = [
                {
                    "trace_id": trace_id,
                    "cost_usd": amount if math.isfinite(amount) else None,
                    "unproven_attempts": count,
                }
                for trace_id, amount, count in self.db.execute(
                    """SELECT trace_id, cost, unproven FROM openai_trace_spend WHERE day=:day
                    UNION ALL SELECT trace_id, cost, attempts FROM openai_reservations WHERE day=:day""",
                    {"day": day},
                )
            ]
        return result

    def _backfill_daily_spend(self):
        exists = "SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_spend'"
        if self.db.execute(exists).fetchone():
            return
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute(exists).fetchone():
                return
            self.db.execute("""
                CREATE TABLE daily_spend (
                    day TEXT NOT NULL, provider TEXT NOT NULL, cost REAL NOT NULL,
                    PRIMARY KEY(day, provider))
            """)
            for timestamp, data in self.db.execute(
                "SELECT timestamp, data FROM traces"
            ):
                self._add_daily_spend(timestamp, json.loads(data)["attempts"])

    def _add_daily_spend(self, timestamp, attempts):
        for attempt in attempts:
            if not attempt["called"]:
                continue
            day = attempt.get("daily_day") or timestamp[:10]
            cost = attempt["cost_usd"]
            if cost is None and attempt.get("cost_basis") == "upper_bound":
                cost = attempt.get("cost_upper_bound_usd")
            if type(cost) not in (int, float) or not math.isfinite(cost) or cost < 0:
                cost = math.inf
            self.db.execute(
                """INSERT INTO daily_spend VALUES (?, ?, ?)
                ON CONFLICT(day, provider) DO UPDATE SET cost = cost + excluded.cost""",
                (day, json.dumps(attempt.get("provider")), cost),
            )

    def traces(self, since=None):
        rows = self.db.execute(
            "SELECT data FROM traces WHERE timestamp >= ? ORDER BY timestamp",
            (since or "",),
        )
        return [json.loads(r[0]) for r in rows]

    def window_traces(self, since, until):
        rows = self.db.execute(
            "SELECT data FROM traces WHERE timestamp >= ? AND timestamp < ?"
            " ORDER BY timestamp DESC, id DESC",
            (since, until),
        )
        return (json.loads(row[0]) for row in rows)

    def latest_route_trace(self, route):
        routes = (route, "default") if route == "route:default" else (route,)
        params = ", ".join("?" for _ in routes)
        row = self.db.execute(
            f"SELECT data FROM traces WHERE json_extract(data, '$.route') IN ({params})"
            " ORDER BY timestamp DESC, id DESC LIMIT 1",
            routes,
        ).fetchone()
        return json.loads(row[0]) if row else None

    def trace(self, trace_id):
        row = self.db.execute(
            "SELECT data FROM traces WHERE id=?", (trace_id,)
        ).fetchone()
        return json.loads(row[0]) if row else None

    def record_task_outcome(self, trace, success):
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO task_outcomes VALUES (?, ?, ?, ?, ?)",
                (
                    trace["trace_id"],
                    trace["routing_decision"],
                    trace["provider"],
                    trace["model"],
                    success,
                ),
            )
            row = self.db.execute(
                "SELECT success FROM task_outcomes WHERE trace_id=?",
                (trace["trace_id"],),
            ).fetchone()
            if bool(row[0]) != success:
                return False
            self.db.execute(
                "UPDATE traces SET data=json_set(data, '$.task_success', json(?)) WHERE id=?",
                (json.dumps(success), trace["trace_id"]),
            )
            return True

    def task_outcomes(self, task):
        return {
            (provider, model): (successes, count)
            for provider, model, successes, count in self.db.execute(
                "SELECT provider, model, SUM(success), COUNT(*) FROM task_outcomes "
                "WHERE task=? GROUP BY provider, model",
                (task,),
            )
        }

    def daily_committed(self, day):
        return math.fsum(
            cost
            for (cost,) in self.db.execute(
                "SELECT cost FROM daily_spend WHERE day=? UNION ALL "
                "SELECT cost FROM daily_reservations WHERE day=?",
                (day, day),
            )
        )

    # -- credit offers (#1631) ------------------------------------------------
    # A credit offer is a balance an operator recorded from a provider source
    # at verification time. Routing may only spend it while the record is
    # fresh and unexpired; anything else is treated as no credit at all.

    def set_credit_offer(
        self,
        provider,
        balance_usd=None,
        expires_at=None,
        verified_at=None,
        models=None,
        source="",
        unit="USD",
        *,
        balance=None,
    ):
        if balance is None:
            balance = balance_usd
        elif balance_usd is not None:
            raise ValueError("credit balance and balance_usd are mutually exclusive")
        if (
            type(balance) not in (int, float)
            or not math.isfinite(balance)
            or balance < 0
        ):
            raise ValueError("credit balance must be a finite non-negative amount")
        if not isinstance(unit, str) or not unit:
            raise ValueError("credit unit must be a non-empty string")
        for label, value in (("expires_at", expires_at), ("verified_at", verified_at)):
            if label == "expires_at" and value is None:
                continue
            try:
                datetime.fromisoformat(value)
            except (TypeError, ValueError) as error:
                raise ValueError(f"credit {label} must be an ISO timestamp") from error
        if models is not None and (
            not isinstance(models, list)
            or not all(isinstance(model, str) and model for model in models)
        ):
            raise ValueError("credit models must be a list of model ids")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.execute(
                """INSERT INTO credit_offers VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(provider) DO UPDATE SET
                    balance = excluded.balance, unit = excluded.unit,
                    expires_at = excluded.expires_at,
                    verified_at = excluded.verified_at,
                    models = excluded.models, source = excluded.source""",
                (
                    provider,
                    float(balance),
                    unit,
                    expires_at,
                    verified_at,
                    json.dumps(models) if models is not None else None,
                    source,
                ),
            )

    def _credit_offer(self, row):
        offer = {
            "provider": row["provider"],
            "balance": row["balance"],
            "unit": row["unit"],
            "expires_at": row["expires_at"],
            "verified_at": row["verified_at"],
            "models": json.loads(row["models"]) if row["models"] else None,
            "source": row["source"],
        }
        if offer["unit"] == "USD":
            offer["balance_usd"] = offer["balance"]
        return offer

    def credit_offer(self, provider, at=None):
        """The recorded USD offer, or None when unusable for routing."""
        at = at or now()
        row = self.db.execute(
            "SELECT provider, balance, unit, expires_at, verified_at, models, source "
            "FROM credit_offers WHERE provider=?",
            (provider,),
        ).fetchone()
        if row is None:
            return None
        offer = self._credit_offer(row)
        if offer["unit"] != "USD" or offer["expires_at"] is None:
            return None
        current = datetime.fromisoformat(at)
        if datetime.fromisoformat(offer["expires_at"]) <= current:
            return None
        verified = datetime.fromisoformat(offer["verified_at"])
        if (current - verified).total_seconds() > CREDIT_FRESH_SECONDS:
            return None
        return offer

    def _credit_remaining(self, offer, at=None):
        at = at or now()
        if offer["unit"] != "USD":
            return offer["balance"]
        settled = math.fsum(
            cost
            for (cost,) in self.db.execute(
                "SELECT cost FROM credit_spend WHERE provider=? AND settled_at>=?",
                (offer["provider"], offer["verified_at"]),
            )
        )
        current = datetime.fromisoformat(at)
        reserved = math.fsum(
            cost
            for cost, reserved_at in self.db.execute(
                "SELECT cost, reserved_at FROM credit_reservations WHERE provider=?",
                (offer["provider"],),
            )
            if (current - datetime.fromisoformat(reserved_at)).total_seconds()
            <= CREDIT_RESERVATION_SECONDS
        )
        return offer["balance"] - settled - reserved

    def credit_offers(self):
        """Every recorded offer and its last known remaining native amount."""
        offers = []
        for row in self.db.execute(
            "SELECT provider, balance, unit, expires_at, verified_at, models, source "
            "FROM credit_offers ORDER BY provider"
        ):
            offer = self._credit_offer(row)
            offer["remaining"] = self._credit_remaining(offer)
            offers.append(offer)
        return offers

    def credit_remaining(self, provider, at=None):
        """Verified USD balance minus settled spend and live reservations.

        None when there is no fresh, unexpired offer with known expiry. Settled
        spend counts from the verification time (the balance already reflects
        earlier spend); reservations older than CREDIT_RESERVATION_SECONDS no
        longer pin the balance.
        """
        at = at or now()
        offer = self.credit_offer(provider, at)
        if offer is None:
            return None
        return self._credit_remaining(offer, at)

    def reserve_credit(self, trace_id, provider, amount, at=None):
        """Atomically hold `amount` of the provider's credit for one trace.

        False (nothing held) when the offer is stale/expired or the amount
        exceeds what remains, so concurrent traces cannot spend the same
        credit twice; the caller then proceeds as a normal paid attempt.
        """
        at = at or now()
        if type(amount) not in (int, float) or not math.isfinite(amount) or amount < 0:
            return False
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            remaining = self.credit_remaining(provider, at)
            if remaining is None or amount > remaining:
                return False
            self.db.execute(
                """INSERT INTO credit_reservations VALUES (?, ?, ?, ?)
                ON CONFLICT(trace_id, provider) DO UPDATE SET
                    cost = cost + excluded.cost, reserved_at = excluded.reserved_at""",
                (trace_id, provider, float(amount), at),
            )
        return True

    def _settle_credit_spend(self, trace):
        """Record credit-covered attempt costs as settled and release holds."""
        for attempt in trace["attempts"]:
            if not attempt.get("credit"):
                continue
            cost = attempt["cost_usd"]
            if type(cost) not in (int, float) or not math.isfinite(cost) or cost < 0:
                continue
            self.db.execute(
                """INSERT INTO credit_spend VALUES (?, ?, ?, ?)
                ON CONFLICT(trace_id, provider) DO UPDATE SET
                    cost = cost + excluded.cost, settled_at = excluded.settled_at""",
                (trace["trace_id"], attempt["provider"], cost, trace["timestamp"]),
            )
        self.db.execute(
            "DELETE FROM credit_reservations WHERE trace_id=?", (trace["trace_id"],)
        )

    def spend_today(self, free_providers=()):
        """Count each dispatched attempt; unbounded spend exhausts any budget."""
        day = datetime.now(UTC).date().isoformat()
        return sum(
            (
                cost
                for provider, cost in self.db.execute(
                    "SELECT provider, cost FROM daily_spend WHERE day=?", (day,)
                )
                if json.loads(provider) not in free_providers
            ),
            0.0,
        )

    def repeated_tools(self, session, signatures):
        if not session:
            return False
        repeated = False
        with self.db:
            for signature in signatures:
                cursor = self.db.execute(
                    "INSERT OR IGNORE INTO tool_calls VALUES (?, ?)",
                    (session, signature),
                )
                repeated |= cursor.rowcount == 0
        return repeated

    def close(self):
        self.db.close()
