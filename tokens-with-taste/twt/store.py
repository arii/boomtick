import json
import math
import os
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path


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
        self.db.executescript("""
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
            CREATE TABLE IF NOT EXISTS traces (
                id TEXT PRIMARY KEY, timestamp TEXT NOT NULL, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS trace_reservations (id TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS attempts (
                trace_id TEXT NOT NULL, ordinal INTEGER NOT NULL, data TEXT NOT NULL,
                PRIMARY KEY(trace_id, ordinal));
            CREATE TABLE IF NOT EXISTS tool_calls (
                session TEXT NOT NULL, signature TEXT NOT NULL,
                PRIMARY KEY(session, signature));
            DELETE FROM models WHERE id LIKE '%:batch';
        """)
        self.db.commit()
        os.chmod(self.path, 0o600)

    def replace_models(self, provider, models):
        with self.db:
            self.db.execute("DELETE FROM models WHERE provider=?", (provider,))
            self.db.executemany(
                "INSERT INTO models VALUES (?, ?, ?)",
                [(provider, m["id"], json.dumps(m)) for m in models],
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

    def cool_model(self, provider, model, retry_at, reason, wait):
        with self.db:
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

    def traces(self, since=None):
        rows = self.db.execute(
            "SELECT data FROM traces WHERE timestamp >= ? ORDER BY timestamp",
            (since or "",),
        )
        return [json.loads(r[0]) for r in rows]

    def trace(self, trace_id):
        row = self.db.execute(
            "SELECT data FROM traces WHERE id=?", (trace_id,)
        ).fetchone()
        return json.loads(row[0]) if row else None

    def spend_today(self, free_providers=()):
        """Count each dispatched attempt; unbounded spend exhausts any budget."""
        day = datetime.now(UTC).date().isoformat()
        total = 0.0
        for trace in self.traces(day):
            for attempt in trace["attempts"]:
                if not attempt["called"] or attempt.get("provider") in free_providers:
                    continue
                cost = attempt["cost_usd"]
                if cost is None and attempt.get("cost_basis") == "upper_bound":
                    cost = attempt.get("cost_upper_bound_usd")
                if (
                    type(cost) not in (int, float)
                    or not math.isfinite(cost)
                    or cost < 0
                ):
                    cost = math.inf
                total += cost
        return total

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
