"""Append-only, idempotent persistence for historical agent replay events.

This store is research-only: it does not connect to exchanges or authorize trades.
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class ReplayEvent:
    event_id: str
    agent_id: str
    symbol: str
    timeframe: str
    timestamp: str
    regime: str
    direction: str
    gross_return_bps: float
    cost_bps: float
    net_return_bps: float
    confidence: float | None = None
    strategy_version: str = "unknown"
    data_snapshot_id: str = "unknown"

    def normalized(self) -> dict[str, Any]:
        if not isinstance(self.direction, str) or self.direction not in {
            "LONG",
            "SHORT",
            "NEUTRAL",
        }:
            raise ValueError("direction must be LONG, SHORT, or NEUTRAL")
        text_fields = (
            self.event_id,
            self.agent_id,
            self.symbol,
            self.timeframe,
            self.timestamp,
            self.regime,
            self.strategy_version,
            self.data_snapshot_id,
        )
        if any(not isinstance(value, str) or not value.strip() for value in text_fields):
            raise ValueError("Replay event string fields must be non-empty")
        try:
            timestamp = datetime.fromisoformat(self.timestamp.replace("Z", "+00:00"))
        except (ValueError, TypeError) as exc:
            raise ValueError("timestamp must be ISO-8601") from exc
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ValueError("timestamp must be timezone-aware")
        numeric = (self.gross_return_bps, self.cost_bps, self.net_return_bps)
        if any(
            isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
            for v in numeric
        ):
            raise ValueError("returns and costs must be finite numeric values")
        if self.cost_bps < 0:
            raise ValueError("cost_bps cannot be negative")
        if self.confidence is not None and (
            isinstance(self.confidence, bool)
            or not isinstance(self.confidence, (int, float))
            or not math.isfinite(self.confidence)
            or not 0 <= self.confidence <= 1
        ):
            raise ValueError("confidence must be finite and between 0 and 1")
        payload = asdict(self)
        payload["symbol"] = self.symbol.strip().upper()
        payload["timestamp"] = timestamp.astimezone(UTC).isoformat()
        return payload


def _canonical(payload: dict[str, Any]) -> str:
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


def _digest(previous_hash: str, payload_json: str) -> str:
    return hashlib.sha256(f"{previous_hash}:{payload_json}".encode()).hexdigest()


class ReplayEventStore:
    """SQLite append-only event journal with deduplication and hash-chain verification."""

    def __init__(self, database: str | Path = "runtime/replay_events.sqlite3") -> None:
        self.database = str(database)
        if self.database != ":memory:":
            Path(self.database).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.database, timeout=10)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA busy_timeout=10000")
        if self.database != ":memory:":
            self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript("""
            CREATE TABLE IF NOT EXISTS replay_events (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT NOT NULL UNIQUE,
                payload_json TEXT NOT NULL,
                previous_hash TEXT NOT NULL,
                record_hash TEXT NOT NULL
            );
            CREATE TRIGGER IF NOT EXISTS replay_events_no_update
            BEFORE UPDATE ON replay_events
            BEGIN SELECT RAISE(ABORT, 'replay journal is append-only'); END;
            CREATE TRIGGER IF NOT EXISTS replay_events_no_delete
            BEFORE DELETE ON replay_events
            BEGIN SELECT RAISE(ABORT, 'replay journal is append-only'); END;
        """)
        self._db.commit()

    def verify(self) -> tuple[bool, int, int | None]:
        previous = ""
        rows = self._db.execute("SELECT * FROM replay_events ORDER BY sequence").fetchall()
        for row in rows:
            if row["previous_hash"] != previous:
                return False, len(rows), int(row["sequence"])
            expected = _digest(previous, row["payload_json"])
            if row["record_hash"] != expected:
                return False, len(rows), int(row["sequence"])
            try:
                payload = json.loads(row["payload_json"])
            except (TypeError, ValueError):
                return False, len(rows), int(row["sequence"])
            if (
                payload.get("event_id") != row["event_id"]
                or _canonical(payload) != row["payload_json"]
            ):
                return False, len(rows), int(row["sequence"])
            previous = expected
        return True, len(rows), None

    def append(self, event: ReplayEvent) -> bool:
        payload = event.normalized()
        payload_json = _canonical(payload)
        self._db.execute("BEGIN IMMEDIATE")
        try:
            existing = self._db.execute(
                "SELECT payload_json FROM replay_events WHERE event_id=?", (event.event_id,)
            ).fetchone()
            if existing is not None:
                if existing["payload_json"] != payload_json:
                    raise ValueError("event_id already exists with different payload")
                self._db.commit()
                return False
            valid, _, broken_sequence = self.verify()
            if not valid:
                raise ValueError(f"replay journal integrity failure at sequence {broken_sequence}")
            last = self._db.execute(
                "SELECT record_hash FROM replay_events ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            previous = last["record_hash"] if last else ""
            record_hash = _digest(previous, payload_json)
            self._db.execute(
                "INSERT INTO replay_events(event_id,payload_json,previous_hash,record_hash) "
                "VALUES(?,?,?,?)",
                (event.event_id, payload_json, previous, record_hash),
            )
            self._db.commit()
            return True
        except Exception:
            self._db.rollback()
            raise

    def list_events(
        self, *, agent_id: str | None = None, symbol: str | None = None, limit: int = 1000
    ) -> list[dict[str, Any]]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10000:
            raise ValueError("limit must be between 1 and 10000")
        clauses: list[str] = []
        args: list[Any] = []
        if agent_id is not None:
            if not agent_id.strip():
                raise ValueError("agent_id filter cannot be empty")
            clauses.append("json_extract(payload_json, '$.agent_id') = ?")
            args.append(agent_id)
        if symbol is not None:
            if not symbol.strip():
                raise ValueError("symbol filter cannot be empty")
            clauses.append("json_extract(payload_json, '$.symbol') = ?")
            args.append(symbol.strip().upper())
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        rows = self._db.execute(
            f"SELECT payload_json FROM replay_events{where} ORDER BY sequence DESC LIMIT ?",
            (*args, limit),
        ).fetchall()
        return [json.loads(row["payload_json"]) for row in rows]

    def count(self) -> int:
        return int(self._db.execute("SELECT COUNT(*) FROM replay_events").fetchone()[0])

    def close(self) -> None:
        self._db.close()
