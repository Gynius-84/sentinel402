"""SQLite audit trail, rolling spend accounting, revocation and approval queue."""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def isoformat(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


class Ledger:
    """Small local ledger; amounts are decimal strings of atomic token units."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._connect() as conn:
            conn.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    url TEXT NOT NULL DEFAULT '',
                    pay_to TEXT NOT NULL DEFAULT '',
                    asset TEXT NOT NULL DEFAULT '',
                    amount_atomic TEXT NOT NULL DEFAULT '0',
                    tx_hash TEXT,
                    decision_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE INDEX IF NOT EXISTS events_agent_ts ON events(agent_id, ts);
                CREATE TABLE IF NOT EXISTS queue (
                    id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    url TEXT NOT NULL,
                    status TEXT NOT NULL,
                    requirement_json TEXT NOT NULL,
                    decision_json TEXT NOT NULL,
                    build_only INTEGER NOT NULL DEFAULT 1,
                    payload_path TEXT,
                    tx_hash TEXT
                );
                CREATE TABLE IF NOT EXISTS revocations (
                    agent_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL
                );
                """
            )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    def add_event(
        self,
        agent_id: str,
        kind: str,
        *,
        url: str = "",
        pay_to: str = "",
        asset: str = "",
        amount_atomic: str | int = "0",
        tx_hash: str | None = None,
        decision: dict[str, Any] | None = None,
        ts: datetime | None = None,
    ) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """INSERT INTO events
                   (ts, agent_id, kind, url, pay_to, asset, amount_atomic, tx_hash, decision_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    isoformat(ts or utc_now()), agent_id, kind, url, pay_to, asset,
                    str(amount_atomic), tx_hash,
                    json.dumps(decision or {}, sort_keys=True, separators=(",", ":")),
                ),
            )
            return int(cur.lastrowid)

    def rolling_spend(
        self, agent_id: str | None, asset: str, *, now: datetime | None = None,
        window_seconds: int = 86400,
    ) -> int:
        """Return confirmed spend; ``agent_id=None`` means the global wallet budget."""
        now = now or utc_now()
        cutoff = isoformat(now - timedelta(seconds=window_seconds))
        with self._lock, self._connect() as conn:
            if agent_id is None:
                rows = conn.execute(
                    """SELECT amount_atomic FROM events
                       WHERE asset=? AND kind='payment_confirmed' AND ts>=?""",
                    (asset, cutoff),
                ).fetchall()
            else:
                rows = conn.execute(
                    """SELECT amount_atomic FROM events
                       WHERE agent_id=? AND asset=? AND kind='payment_confirmed' AND ts>=?""",
                    (agent_id, asset, cutoff),
                ).fetchall()
        return sum(int(row["amount_atomic"]) for row in rows)

    def recent_events(self, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]

    def enqueue(
        self, agent_id: str, url: str, requirement: dict[str, Any],
        decision: dict[str, Any],
    ) -> str:
        queue_id = uuid.uuid4().hex
        now = isoformat(utc_now())
        with self._lock, self._connect() as conn:
            conn.execute(
                """INSERT INTO queue
                   (id, created_at, updated_at, agent_id, url, status,
                    requirement_json, decision_json, build_only)
                   VALUES (?, ?, ?, ?, ?, 'pending_approval', ?, ?, 1)""",
                (
                    queue_id, now, now, agent_id, url,
                    json.dumps(requirement, sort_keys=True),
                    json.dumps(decision, sort_keys=True),
                ),
            )
        return queue_id

    def get_queue(self, queue_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM queue WHERE id=?", (queue_id,)).fetchone()
        return dict(row) if row else None

    def list_queue(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM queue ORDER BY created_at DESC LIMIT ?",
                (max(1, min(int(limit), 500)),),
            ).fetchall()
        return [dict(row) for row in rows]

    def update_queue(self, queue_id: str, **fields: Any) -> bool:
        allowed = {"status", "payload_path", "tx_hash", "decision_json"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"unsupported queue fields: {sorted(unknown)}")
        if not fields:
            return False
        assignments = ", ".join(f"{key}=?" for key in fields)
        values = list(fields.values()) + [isoformat(utc_now()), queue_id]
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                f"UPDATE queue SET {assignments}, updated_at=? WHERE id=?", values
            )
            return cur.rowcount == 1

    def revoke(self, agent_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO revocations(agent_id, created_at) VALUES (?, ?)",
                (agent_id, isoformat(utc_now())),
            )

    def unrevoke(self, agent_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM revocations WHERE agent_id=?", (agent_id,))

    def is_revoked(self, agent_id: str) -> bool:
        with self._lock, self._connect() as conn:
            return conn.execute(
                "SELECT 1 FROM revocations WHERE agent_id=?", (agent_id,)
            ).fetchone() is not None
