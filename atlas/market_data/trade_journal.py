"""Append-only SQLite journal for public trade observations and PIT audit results."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from atlas.market_data.trade_integrity import (
    TradeIntegrityReport,
    TradeObservation,
    audit_trade_events,
)


@dataclass(frozen=True, slots=True)
class TradeJournalResult:
    inserted: int
    already_present: int
    audit: TradeIntegrityReport


class TradeJournal:
    """Durable raw-preserving journal; invalid events are stored but never certified."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        db = self._connect()
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute(
                """CREATE TABLE IF NOT EXISTS trade_observations(
                    ingestion_id TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    instrument TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    trade_id TEXT,
                    event_time TEXT,
                    received_at TEXT NOT NULL,
                    processed_at TEXT NOT NULL,
                    timestamp_precision TEXT,
                    source_clock TEXT NOT NULL,
                    source_timezone TEXT NOT NULL,
                    price TEXT NOT NULL,
                    quantity TEXT NOT NULL,
                    side TEXT NOT NULL,
                    sequence INTEGER,
                    raw_payload_hash TEXT,
                    raw_payload_json TEXT,
                    audit_state TEXT NOT NULL,
                    audit_errors_json TEXT NOT NULL,
                    ingested_at TEXT NOT NULL
                )"""
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_trade_journal_stream "
                "ON trade_observations(source,instrument,channel,event_time,received_at)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_trade_journal_native_id "
                "ON trade_observations(source,instrument,channel,trade_id)"
            )
            db.executescript(
                """CREATE TRIGGER IF NOT EXISTS trade_journal_no_update
                   BEFORE UPDATE ON trade_observations
                   BEGIN SELECT RAISE(ABORT, 'trade journal is append-only'); END;
                   CREATE TRIGGER IF NOT EXISTS trade_journal_no_delete
                   BEFORE DELETE ON trade_observations
                   BEGIN SELECT RAISE(ABORT, 'trade journal is append-only'); END;"""
            )
            db.commit()
        finally:
            db.close()

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.execute("PRAGMA busy_timeout=15000")
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @staticmethod
    def _iso(value: datetime | None) -> str | None:
        if value is None:
            return None
        return value.isoformat()

    @staticmethod
    def _ingestion_id(item: TradeObservation) -> str:
        # Exact-observation idempotency, not a substitute for the exchange trade ID.
        identity = "|".join(
            (
                item.source,
                item.instrument,
                item.channel,
                item.trade_id or "",
                item.event_time.isoformat() if item.event_time else "",
                item.received_at.isoformat(),
                item.processed_at.isoformat(),
                item.raw_payload_hash or "",
            )
        )
        return hashlib.sha256(identity.encode("utf-8")).hexdigest()

    def append_batch(
        self,
        trades: Iterable[TradeObservation],
        *,
        as_of: datetime,
        max_event_age_seconds: float,
        max_future_skew_seconds: float = 5.0,
        max_receive_latency_seconds: float | None = None,
        sequence_guaranteed: bool = False,
    ) -> TradeJournalResult:
        rows = tuple(trades)
        report = audit_trade_events(
            rows,
            as_of=as_of,
            max_event_age_seconds=max_event_age_seconds,
            max_future_skew_seconds=max_future_skew_seconds,
            max_receive_latency_seconds=max_receive_latency_seconds,
            sequence_guaranteed=sequence_guaranteed,
        )
        inserted = 0
        already_present = 0
        ingested_at = datetime.now(UTC).isoformat()
        db = self._connect()
        try:
            for item in rows:
                ingestion_id = self._ingestion_id(item)
                raw_json = (
                    json.dumps(
                        item.raw_payload,
                        sort_keys=True,
                        separators=(",", ":"),
                        ensure_ascii=False,
                        default=str,
                    )
                    if item.raw_payload is not None
                    else None
                )
                cursor = db.execute(
                    """INSERT OR IGNORE INTO trade_observations(
                        ingestion_id,source,instrument,channel,trade_id,event_time,
                        received_at,processed_at,timestamp_precision,source_clock,
                        source_timezone,price,quantity,side,sequence,raw_payload_hash,
                        raw_payload_json,audit_state,audit_errors_json,ingested_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        ingestion_id,
                        item.source,
                        item.instrument,
                        item.channel,
                        item.trade_id,
                        self._iso(item.event_time),
                        self._iso(item.received_at),
                        self._iso(item.processed_at),
                        item.timestamp_precision,
                        item.source_clock,
                        item.source_timezone,
                        str(item.price),
                        str(item.quantity),
                        item.side,
                        item.sequence,
                        item.raw_payload_hash,
                        raw_json,
                        report.state,
                        json.dumps(report.errors, ensure_ascii=False),
                        ingested_at,
                    ),
                )
                if cursor.rowcount:
                    inserted += 1
                else:
                    already_present += 1
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
        return TradeJournalResult(inserted, already_present, report)

    def read(
        self,
        *,
        source: str | None = None,
        instrument: str | None = None,
        limit: int = 1000,
    ) -> list[dict[str, object]]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100_000:
            raise ValueError("limit must be between 1 and 100000")
        clauses, params = [], []
        if source:
            clauses.append("source=?")
            params.append(source)
        if instrument:
            clauses.append("instrument=?")
            params.append(instrument)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        db = self._connect()
        try:
            rows = db.execute(
                "SELECT * FROM trade_observations"
                + where
                + " ORDER BY event_time ASC, received_at ASC LIMIT ?",
                (*params, limit),
            ).fetchall()
            names = [item[1] for item in db.execute("PRAGMA table_info(trade_observations)")]
            return [dict(zip(names, row, strict=True)) for row in rows]
        finally:
            db.close()

    def count(self) -> int:
        db = self._connect()
        try:
            return int(db.execute("SELECT COUNT(*) FROM trade_observations").fetchone()[0])
        finally:
            db.close()
