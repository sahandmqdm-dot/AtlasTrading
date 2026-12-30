"""Canonical Atlas market-data database bootstrap and append-only event store.

Windows Atlas is the system of record. Edge collectors may stage batches, but
only this module's import transaction may mark a batch as imported.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MARKET_DATA_DB = REPO_ROOT / "runtime" / "atlas_market_data.sqlite3"
SCHEMA_VERSION = 2


class MarketDataConflictError(ValueError):
    """Raised when an immutable event identifier is reused with new content."""


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _json_object(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _validate_event(event: dict[str, Any]) -> str:
    required = (
        "event_id",
        "venue",
        "symbol",
        "market_type",
        "kind",
        "received_at",
        "observed_at",
        "source",
        "payload",
        "schema_version",
    )
    missing = [key for key in required if key not in event or event[key] is None]
    if missing:
        raise ValueError(f"Missing required event fields: {','.join(missing)}")
    for key in ("event_id", "venue", "symbol", "kind", "source"):
        if not isinstance(event[key], str) or not event[key].strip():
            raise ValueError(f"{key} must be a non-empty string")
    if event["market_type"] not in {"SPOT", "MARGIN", "PERPETUAL", "UNKNOWN"}:
        raise ValueError("Unsupported market_type")
    if isinstance(event["schema_version"], bool) or int(event["schema_version"]) < 1:
        raise ValueError("schema_version must be a positive integer")
    if event.get("exchange_ts_ms") is not None and (
        isinstance(event["exchange_ts_ms"], bool) or not isinstance(event["exchange_ts_ms"], int)
    ):
        raise ValueError("exchange_ts_ms must be an integer")
    for key in ("received_at", "observed_at", "available_at"):
        value = event.get(key)
        if value is not None:
            if not isinstance(value, str):
                raise ValueError(f"{key} must be an ISO-8601 string")
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raise ValueError(f"{key} must be timezone-aware")
    if not isinstance(event["payload"], dict):
        raise ValueError("payload must be a JSON object")
    raw_hash = event.get("raw_payload_hash")
    if raw_hash is not None and (
        not isinstance(raw_hash, str)
        or len(raw_hash) != 64
        or any(c not in "0123456789abcdef" for c in raw_hash.lower())
    ):
        raise ValueError("raw_payload_hash must be a SHA-256 hex digest")
    clock_evidence_id = event.get("clock_authority_evidence_id")
    if clock_evidence_id is not None and (
        not isinstance(clock_evidence_id, str) or not clock_evidence_id.strip()
    ):
        raise ValueError("clock_authority_evidence_id must be a non-empty string")
    return _json_object(event["payload"])


class AtlasMarketDataDatabase:
    """Canonical SQLite store for candles, generic events, and import receipts."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path or DEFAULT_MARKET_DATA_DB).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=30000")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        return db

    def _initialize(self) -> None:
        with sqlite3.connect(self.path, timeout=30) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA foreign_keys=ON")
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS market_data_meta(
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS schema_migrations(
                    version INTEGER PRIMARY KEY,
                    applied_at TEXT NOT NULL,
                    description TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS instrument_catalog(
                    venue TEXT NOT NULL,
                    instrument_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    market_type TEXT NOT NULL CHECK(market_type IN
                        ('SPOT','MARGIN','PERPETUAL','UNKNOWN')),
                    base_asset TEXT,
                    quote_asset TEXT,
                    settle_asset TEXT,
                    status TEXT NOT NULL DEFAULT 'UNVERIFIED',
                    raw_json TEXT NOT NULL,
                    observed_at TEXT,
                    received_at TEXT NOT NULL,
                    source_batch_id TEXT,
                    PRIMARY KEY(venue, instrument_id, market_type)
                );
                CREATE INDEX IF NOT EXISTS idx_instruments_symbol
                    ON instrument_catalog(symbol, market_type, venue);
                CREATE TABLE IF NOT EXISTS market_events(
                    event_id TEXT PRIMARY KEY,
                    venue TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    market_type TEXT NOT NULL CHECK(market_type IN
                        ('SPOT','MARGIN','PERPETUAL','UNKNOWN')),
                    kind TEXT NOT NULL,
                    exchange_ts_ms INTEGER,
                    received_at TEXT NOT NULL,
                    available_at TEXT,
                    observed_at TEXT NOT NULL,
                    source TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    schema_version INTEGER NOT NULL,
                    sequence INTEGER,
                    snapshot_id TEXT,
                    is_backfill INTEGER NOT NULL DEFAULT 0 CHECK(is_backfill IN (0,1)),
                    raw_payload_hash TEXT,
                    clock_authority_evidence_id TEXT,
                    inserted_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_market_events_lookup
                    ON market_events(venue, symbol, kind, observed_at);
                CREATE INDEX IF NOT EXISTS idx_market_events_pit
                    ON market_events(available_at, received_at, observed_at);
                CREATE INDEX IF NOT EXISTS idx_market_events_snapshot
                    ON market_events(snapshot_id, kind);
                CREATE TABLE IF NOT EXISTS ingestion_batches(
                    batch_id TEXT PRIMARY KEY,
                    source_node TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    byte_count INTEGER NOT NULL CHECK(byte_count >= 0),
                    event_count INTEGER NOT NULL CHECK(event_count >= 0),
                    status TEXT NOT NULL CHECK(status IN
                        ('RECEIVING','VALIDATED','IMPORTED','FAILED')),
                    received_at TEXT NOT NULL,
                    imported_at TEXT,
                    manifest_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS transfer_receipts(
                    batch_id TEXT PRIMARY KEY REFERENCES ingestion_batches(batch_id),
                    sha256 TEXT NOT NULL,
                    byte_count INTEGER NOT NULL,
                    imported_event_count INTEGER NOT NULL,
                    readback_hash TEXT NOT NULL,
                    acknowledged_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS catalog_import_batches(
                    batch_id TEXT PRIMARY KEY,
                    source_node TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    byte_count INTEGER NOT NULL CHECK(byte_count >= 0),
                    instrument_count INTEGER NOT NULL CHECK(instrument_count >= 0),
                    status TEXT NOT NULL CHECK(status IN
                        ('RECEIVING','VALIDATED','IMPORTED','FAILED')),
                    received_at TEXT NOT NULL,
                    imported_at TEXT,
                    manifest_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS catalog_transfer_receipts(
                    batch_id TEXT PRIMARY KEY REFERENCES catalog_import_batches(batch_id),
                    sha256 TEXT NOT NULL,
                    byte_count INTEGER NOT NULL,
                    imported_instrument_count INTEGER NOT NULL,
                    readback_hash TEXT NOT NULL,
                    acknowledged_at TEXT NOT NULL
                );
                """
            )
            market_event_columns = {
                item[1] for item in db.execute("PRAGMA table_info(market_events)")
            }
            if "clock_authority_evidence_id" not in market_event_columns:
                db.execute(
                    "ALTER TABLE market_events ADD COLUMN clock_authority_evidence_id TEXT"
                )
            row = db.execute(
                "SELECT value FROM market_data_meta WHERE key='schema_version'"
            ).fetchone()
            if row is not None and int(row[0]) > SCHEMA_VERSION:
                raise RuntimeError("Database schema is newer than this Atlas build")
            now = _utc_now()
            db.execute(
                """INSERT INTO market_data_meta(key,value,updated_at)
                   VALUES('schema_version',?,?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value,
                   updated_at=excluded.updated_at""",
                (str(SCHEMA_VERSION), now),
            )
            db.execute(
                """INSERT OR IGNORE INTO schema_migrations(version,applied_at,description)
                   VALUES(?,?,?)""",
                (
                    SCHEMA_VERSION,
                    now,
                    "Canonical market events, instrument catalog and import receipts",
                ),
            )

    def integrity_check(self) -> str:
        with self.connect() as db:
            result = db.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise sqlite3.DatabaseError(f"Market data integrity check failed: {result}")
        return result

    def insert_event(self, event: dict[str, Any]) -> bool:
        payload_json = _validate_event(event)
        raw_hash = event.get("raw_payload_hash")
        if raw_hash is not None and (
            len(raw_hash) != 64 or any(c not in "0123456789abcdef" for c in raw_hash.lower())
        ):
            raise ValueError("raw_payload_hash must be a SHA-256 hex digest")
        values = (
            event["event_id"],
            event["venue"],
            event["symbol"],
            event["market_type"],
            event["kind"],
            event.get("exchange_ts_ms"),
            event["received_at"],
            event.get("available_at"),
            event["observed_at"],
            event["source"],
            payload_json,
            int(event["schema_version"]),
            event.get("sequence"),
            event.get("snapshot_id"),
            int(bool(event.get("is_backfill", False))),
            raw_hash,
            event.get("clock_authority_evidence_id"),
            _utc_now(),
        )
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute(
                "SELECT venue,symbol,market_type,kind,payload_json,raw_payload_hash,"
                "clock_authority_evidence_id FROM market_events WHERE event_id=?",
                (event["event_id"],),
            ).fetchone()
            if old is not None:
                if tuple(old) != (
                    event["venue"],
                    event["symbol"],
                    event["market_type"],
                    event["kind"],
                    payload_json,
                    raw_hash,
                    event.get("clock_authority_evidence_id"),
                ):
                    raise MarketDataConflictError("Event ID reused with conflicting content")
                db.rollback()
                return False
            db.execute(
                """INSERT INTO market_events(
                    event_id,venue,symbol,market_type,kind,exchange_ts_ms,received_at,
                    available_at,observed_at,source,payload_json,schema_version,sequence,
                    snapshot_id,is_backfill,raw_payload_hash,clock_authority_evidence_id,inserted_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                values,
            )
            db.commit()
        return True

    def begin_batch(
        self,
        batch_id: str,
        source_node: str,
        sha256: str,
        byte_count: int,
        event_count: int,
        manifest: dict[str, Any],
    ) -> None:
        if len(sha256) != 64 or any(c not in "0123456789abcdef" for c in sha256.lower()):
            raise ValueError("Invalid batch SHA-256")
        if byte_count < 0 or event_count < 0:
            raise ValueError("Negative batch size/count")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute(
                "SELECT sha256,byte_count,event_count,status "
                "FROM ingestion_batches WHERE batch_id=?",
                (batch_id,),
            ).fetchone()
            identity = (sha256, byte_count, event_count)
            if old is not None:
                if tuple(old[:3]) != identity:
                    raise MarketDataConflictError("Batch ID reused with conflicting manifest")
                db.rollback()
                return
            db.execute(
                """INSERT INTO ingestion_batches(batch_id,source_node,sha256,byte_count,
                   event_count,status,received_at,manifest_json)
                   VALUES(?,?,?,?,?,'VALIDATED',?,?)""",
                (
                    batch_id,
                    source_node,
                    sha256,
                    byte_count,
                    event_count,
                    _utc_now(),
                    _json_object(manifest),
                ),
            )
            db.commit()

    def import_events(
        self, batch_id: str, events: list[dict[str, Any]], sha256: str, byte_count: int
    ) -> dict[str, Any]:
        """Compatibility wrapper for small in-memory batches."""
        return self.import_event_stream(batch_id, iter(events), len(events), sha256, byte_count)

    def import_event_stream(
        self, batch_id: str, events, expected_count: int, sha256: str, byte_count: int
    ) -> dict[str, Any]:
        """Stream a batch into one atomic transaction with a verified read-back receipt."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            batch = db.execute(
                "SELECT sha256,byte_count,event_count,status "
                "FROM ingestion_batches WHERE batch_id=?",
                (batch_id,),
            ).fetchone()
            if batch is None or tuple(batch[:3]) != (sha256, byte_count, expected_count):
                raise ValueError("Batch identity/count does not match validated manifest")
            if batch["status"] == "IMPORTED":
                receipt = db.execute(
                    "SELECT * FROM transfer_receipts WHERE batch_id=?", (batch_id,)
                ).fetchone()
                if receipt is None:
                    raise sqlite3.DatabaseError("Imported batch has no receipt")
                db.rollback()
                result = dict(receipt)
                result["status"] = "IMPORTED"
                return result

            db.execute("""CREATE TEMP TABLE IF NOT EXISTS incoming_events(
                event_id TEXT PRIMARY KEY, venue TEXT NOT NULL, symbol TEXT NOT NULL,
                market_type TEXT NOT NULL, kind TEXT NOT NULL, exchange_ts_ms INTEGER,
                received_at TEXT NOT NULL, available_at TEXT, observed_at TEXT NOT NULL,
                source TEXT NOT NULL, payload_json TEXT NOT NULL, schema_version INTEGER NOT NULL,
                sequence TEXT, snapshot_id TEXT, is_backfill INTEGER NOT NULL,
                raw_payload_hash TEXT, clock_authority_evidence_id TEXT
            )""")
            db.execute("DELETE FROM incoming_events")
            incoming_rows = []
            processed = 0
            for event in events:
                payload_json = _validate_event(event)
                incoming_rows.append(
                    (
                        event["event_id"],
                        event["venue"],
                        event["symbol"],
                        event["market_type"],
                        event["kind"],
                        event.get("exchange_ts_ms"),
                        event["received_at"],
                        event.get("available_at"),
                        event["observed_at"],
                        event["source"],
                        payload_json,
                        int(event["schema_version"]),
                        event.get("sequence"),
                        event.get("snapshot_id"),
                        int(bool(event.get("is_backfill", False))),
                        event.get("raw_payload_hash"),
                        event.get("clock_authority_evidence_id"),
                    )
                )
                processed += 1
            if processed != expected_count:
                raise sqlite3.DatabaseError(
                    f"Stream count mismatch: expected={expected_count}, processed={processed}"
                )
            if len({row[0] for row in incoming_rows}) != len(incoming_rows):
                raise MarketDataConflictError("Batch contains duplicate event IDs")
            db.executemany(
                """INSERT INTO incoming_events(
                    event_id,venue,symbol,market_type,kind,exchange_ts_ms,received_at,
                    available_at,observed_at,source,payload_json,schema_version,sequence,
                    snapshot_id,is_backfill,raw_payload_hash,clock_authority_evidence_id
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                incoming_rows,
            )
            conflict = db.execute(
                """SELECT i.event_id FROM incoming_events i
                   JOIN market_events e ON e.event_id=i.event_id
                   WHERE e.venue IS NOT i.venue OR e.symbol IS NOT i.symbol
                      OR e.market_type IS NOT i.market_type OR e.kind IS NOT i.kind
                      OR e.payload_json IS NOT i.payload_json
                   LIMIT 1"""
            ).fetchone()
            if conflict is not None:
                raise MarketDataConflictError(
                    "Conflicting event during batch import: " + conflict[0]
                )
            existing_count = db.execute(
                """SELECT COUNT(*) FROM incoming_events i
                   JOIN market_events e ON e.event_id=i.event_id"""
            ).fetchone()[0]
            if existing_count:
                raise MarketDataConflictError(
                    f"Batch contains {existing_count} event IDs already present in canonical store"
                )

            imported_at = _utc_now()
            db.execute(
                """INSERT INTO market_events(
                    event_id,venue,symbol,market_type,kind,exchange_ts_ms,received_at,
                    available_at,observed_at,source,payload_json,schema_version,sequence,
                    snapshot_id,is_backfill,raw_payload_hash,clock_authority_evidence_id,inserted_at
                ) SELECT event_id,venue,symbol,market_type,kind,exchange_ts_ms,received_at,
                         available_at,observed_at,source,payload_json,schema_version,sequence,
                         snapshot_id,is_backfill,raw_payload_hash,clock_authority_evidence_id,?
                  FROM incoming_events""",
                (imported_at,),
            )
            rows = db.execute(
                """SELECT e.event_id,e.payload_json FROM market_events e
                   JOIN incoming_events i ON i.event_id=e.event_id
                   ORDER BY i.event_id"""
            )
            digest = hashlib.sha256()
            readback_count = 0
            for row in rows:
                digest.update(row["event_id"].encode())
                digest.update(bytes((0,)))
                digest.update(row["payload_json"].encode())
                digest.update(bytes((10,)))
                readback_count += 1
            readback_hash = digest.hexdigest()
            if readback_count != expected_count:
                raise sqlite3.DatabaseError("Read-back event count mismatch")
            readback_hash = digest.hexdigest()
            imported_at = _utc_now()
            db.execute(
                "UPDATE ingestion_batches SET status='IMPORTED',imported_at=? WHERE batch_id=?",
                (imported_at, batch_id),
            )
            db.execute(
                """INSERT OR REPLACE INTO transfer_receipts(
                batch_id,sha256,byte_count,imported_event_count,readback_hash,acknowledged_at)
                VALUES(?,?,?,?,?,?)""",
                (batch_id, sha256, byte_count, readback_count, readback_hash, imported_at),
            )
            db.commit()
        return {
            "batch_id": batch_id,
            "sha256": sha256,
            "byte_count": byte_count,
            "imported_event_count": readback_count,
            "readback_hash": readback_hash,
            "status": "IMPORTED",
            "acknowledged_at": imported_at,
        }
