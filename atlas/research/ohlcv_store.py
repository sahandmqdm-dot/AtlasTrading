"""Validated, idempotent OHLCV storage with explicit quote-unit lineage."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from atlas.market_data.base import OHLCV


class DatasetConflictError(ValueError):
    """Raised when an existing timestamp has conflicting candle contents."""


def _validate(candle: OHLCV) -> None:
    if candle.timestamp.tzinfo is None or candle.timestamp.utcoffset() is None:
        raise ValueError("Candle timestamps must be timezone-aware")
    for field_name in ("received_at", "observed_at", "available_at"):
        value = getattr(candle, field_name)
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError(f"Candle {field_name} must be timezone-aware")
    if candle.observed_at is not None and candle.available_at is not None:
        if candle.available_at < candle.observed_at:
            raise ValueError("Candle available_at precedes observed_at")
    if candle.available_at is not None and candle.received_at is not None:
        if candle.received_at < candle.available_at:
            raise ValueError("Candle received_at precedes available_at")
    values = (candle.open, candle.high, candle.low, candle.close, candle.volume)
    if any(not value.is_finite() for value in values):
        raise ValueError("Candle values must be finite")
    if min(candle.open, candle.high, candle.low, candle.close) <= 0 or candle.volume < 0:
        raise ValueError("Prices must be positive and volume non-negative")
    if candle.high < max(candle.open, candle.close, candle.low):
        raise ValueError("Inconsistent OHLC bounds")
    if candle.low > min(candle.open, candle.close, candle.high):
        raise ValueError("Inconsistent OHLC bounds")
    if not candle.symbol or not candle.timeframe or not candle.source:
        raise ValueError("Symbol, timeframe and source are required")
    if candle.volume_unit is not None and candle.volume_unit not in {
        "BASE_ASSET",
        "CONTRACTS",
        "QUOTE_ASSET",
        "UNKNOWN",
    }:
        raise ValueError("Unsupported candle volume_unit")


class OHLCVDatasetStore:
    """Append-only per-candle store; unit metadata is part of immutable identity."""

    def __init__(self, path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS candles(
                    symbol TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    open TEXT NOT NULL,
                    high TEXT NOT NULL,
                    low TEXT NOT NULL,
                    close TEXT NOT NULL,
                    volume TEXT NOT NULL,
                    volume_unit TEXT NOT NULL DEFAULT 'UNKNOWN',
                    source TEXT NOT NULL,
                    quote_unit TEXT NOT NULL DEFAULT 'UNKNOWN',
                    source_price_unit TEXT NOT NULL DEFAULT 'UNKNOWN',
                    normalization TEXT NOT NULL DEFAULT 'LEGACY_UNVERIFIED',
                    PRIMARY KEY(symbol, timeframe, timestamp)
                )"""
            )
            existing = {row[1] for row in db.execute("PRAGMA table_info(candles)")}
            for column, definition in (
                ("volume_unit", "TEXT NOT NULL DEFAULT 'UNKNOWN'"),
                ("quote_unit", "TEXT NOT NULL DEFAULT 'UNKNOWN'"),
                ("source_price_unit", "TEXT NOT NULL DEFAULT 'UNKNOWN'"),
                ("normalization", "TEXT NOT NULL DEFAULT 'LEGACY_UNVERIFIED'"),
            ):
                if column not in existing:
                    db.execute(f"ALTER TABLE candles ADD COLUMN {column} {definition}")
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_candles_lookup "
                "ON candles(symbol, timeframe, timestamp)"
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS raw_payload_archive(
                    sha256 TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    endpoint TEXT NOT NULL,
                    received_at TEXT NOT NULL,
                    payload BLOB NOT NULL,
                    byte_length INTEGER NOT NULL,
                    archived_at TEXT NOT NULL
                )"""
            )
            # Additive sidecar: legacy candles intentionally receive no evidence.
            db.execute(
                """CREATE TABLE IF NOT EXISTS candle_evidence(
                    symbol TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    source_event_id TEXT,
                    source_event_id_kind TEXT,
                    origin TEXT,
                    source_endpoint TEXT,
                    observed_at TEXT,
                    available_at TEXT,
                    received_at TEXT,
                    processed_at TEXT,
                    timestamp_semantics TEXT,
                    source_timezone TEXT,
                    source_clock TEXT,
                    timestamp_precision TEXT,
                    source_timestamp_kind TEXT,
                    raw_payload_hash TEXT,
                    evidence_status TEXT NOT NULL DEFAULT 'INELIGIBLE',
                    PRIMARY KEY(symbol, timeframe, timestamp),
                    FOREIGN KEY(symbol, timeframe, timestamp)
                        REFERENCES candles(symbol, timeframe, timestamp)
                        ON DELETE CASCADE
                )"""
            )
            evidence_columns = {row[1] for row in db.execute("PRAGMA table_info(candle_evidence)")}
            for column, definition in (
                ("source_event_id_kind", "TEXT"),
                ("processed_at", "TEXT"),
                ("timestamp_semantics", "TEXT"),
                ("source_timezone", "TEXT"),
                ("source_clock", "TEXT"),
                ("origin", "TEXT"),
                ("source_endpoint", "TEXT"),
            ):
                if column not in evidence_columns:
                    db.execute(f"ALTER TABLE candle_evidence ADD COLUMN {column} {definition}")

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        try:
            db.execute("PRAGMA busy_timeout=30000")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA foreign_keys=ON")
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _row(candle: OHLCV) -> tuple[str, ...]:
        return tuple(
            str(value)
            for value in (
                candle.open,
                candle.high,
                candle.low,
                candle.close,
                candle.volume,
                candle.volume_unit or "UNKNOWN",
                candle.source,
                candle.quote_unit or "UNKNOWN",
                candle.source_price_unit or "UNKNOWN",
                candle.normalization or "LEGACY_UNVERIFIED",
            )
        )

    def add_candles(self, candles):
        rows = list(candles)
        for item in rows:
            _validate(item)

        seen = {}
        for item in rows:
            key = (
                item.symbol.upper(),
                item.timeframe,
                item.timestamp.astimezone(UTC).isoformat(),
            )
            value = self._row(item)
            if key in seen and seen[key] != value:
                raise DatasetConflictError("Conflicting duplicate timestamp in batch")
            seen[key] = value

        added = 0
        with self._connect() as db:
            for item in rows:
                key = (
                    item.symbol.upper(),
                    item.timeframe,
                    item.timestamp.astimezone(UTC).isoformat(),
                )
                value = (key[0], key[1], key[2], *self._row(item))
                old = db.execute(
                    """SELECT open, high, low, close, volume, volume_unit, source, quote_unit,
                              source_price_unit, normalization
                       FROM candles
                       WHERE symbol=? AND timeframe=? AND timestamp=?""",
                    key,
                ).fetchone()
                if old:
                    if tuple(old) != value[3:]:
                        raise DatasetConflictError(f"Stored candle conflict at {key[2]}")
                    continue
                db.execute(
                    """INSERT INTO candles(
                        symbol, timeframe, timestamp, open, high, low, close, volume, volume_unit,
                        source, quote_unit, source_price_unit, normalization
                    ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    value,
                )
                # Preserve only provenance actually supplied by the adapter.
                # Missing availability/type data stays NULL and cannot be PIT-certified.
                db.execute(
                    """INSERT INTO candle_evidence(
                        symbol, timeframe, timestamp, source_event_id, origin, source_endpoint,
                        observed_at, available_at, received_at, processed_at, timestamp_semantics,
                        source_timezone, source_clock, timestamp_precision, source_timestamp_kind,
                        source_event_id_kind, raw_payload_hash
                    ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        key[0],
                        key[1],
                        key[2],
                        item.source_event_id,
                        item.source,
                        item.source_endpoint,
                        item.observed_at.astimezone(UTC).isoformat()
                        if item.observed_at is not None
                        else None,
                        item.available_at.astimezone(UTC).isoformat()
                        if item.available_at is not None
                        else None,
                        item.received_at.astimezone(UTC).isoformat()
                        if item.received_at is not None
                        else None,
                        item.processed_at.astimezone(UTC).isoformat()
                        if item.processed_at is not None
                        else None,
                        item.timestamp_semantics,
                        item.source_timezone,
                        item.source_clock,
                        item.timestamp_precision,
                        item.source_timestamp_kind,
                        item.source_event_id_kind,
                        item.raw_payload_hash,
                    ),
                )
                if item.raw_payload is not None:
                    if not isinstance(item.raw_payload, bytes):
                        raise ValueError("raw_payload must be bytes")
                    if len(item.raw_payload) > 8 * 1024 * 1024:
                        raise ValueError("raw_payload exceeds 8 MiB safety limit")
                    actual_hash = hashlib.sha256(item.raw_payload).hexdigest()
                    if item.raw_payload_hash != actual_hash:
                        raise ValueError("raw_payload_hash does not match raw_payload bytes")
                    if not item.source_endpoint:
                        raise ValueError("source_endpoint is required with raw_payload")
                    if item.received_at is None:
                        raise ValueError("received_at is required with raw_payload")
                    db.execute(
                        """INSERT OR IGNORE INTO raw_payload_archive(
                            sha256, provider, endpoint, received_at, payload,
                            byte_length, archived_at
                        ) VALUES(?, ?, ?, ?, ?, ?, ?)""",
                        (
                            actual_hash,
                            item.source,
                            item.source_endpoint,
                            item.received_at.astimezone(UTC).isoformat(),
                            sqlite3.Binary(item.raw_payload),
                            len(item.raw_payload),
                            datetime.now(UTC).isoformat(),
                        ),
                    )
                    archived = db.execute(
                        "SELECT payload FROM raw_payload_archive WHERE sha256=?",
                        (actual_hash,),
                    ).fetchone()
                    if archived is None or bytes(archived[0]) != item.raw_payload:
                        raise DatasetConflictError("Content-addressed payload hash collision")
                added += 1
        return added

    def get_candles(self, symbol, timeframe, limit=None):
        query = """SELECT timestamp, open, high, low, close, volume, volume_unit, source,
                          quote_unit, source_price_unit, normalization
                   FROM candles
                   WHERE symbol=? AND timeframe=?
                   ORDER BY timestamp ASC"""
        args = [symbol.upper(), timeframe]
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
                raise ValueError("limit must be positive integer")
            query = """SELECT * FROM (
                           SELECT timestamp, open, high, low, close, volume, volume_unit, source,
                                  quote_unit, source_price_unit, normalization
                           FROM candles
                           WHERE symbol=? AND timeframe=?
                           ORDER BY timestamp DESC LIMIT ?
                       ) ORDER BY timestamp ASC"""
            args.append(limit)
        with self._connect() as db:
            rows = db.execute(query, args).fetchall()
        return [
            OHLCV(
                datetime.fromisoformat(timestamp),
                Decimal(open_value),
                Decimal(high_value),
                Decimal(low_value),
                Decimal(close_value),
                Decimal(volume),
                symbol.upper(),
                timeframe,
                source,
                volume_unit=volume_unit,
                quote_unit=quote_unit,
                source_price_unit=source_price_unit,
                normalization=normalization,
            )
            for (
                timestamp,
                open_value,
                high_value,
                low_value,
                close_value,
                volume,
                volume_unit,
                source,
                quote_unit,
                source_price_unit,
                normalization,
            ) in rows
        ]

    def record_candle_evidence(
        self,
        symbol,
        timeframe,
        timestamp,
        *,
        available_at,
        source_timestamp_kind,
        source_event_id_kind,
    ):
        """Attach explicit source availability semantics to an existing candle.

        This method never derives availability from receipt time or candle time.
        Evidence remains ineligible unless the original adapter supplied a valid
        event ID, receipt timestamp, precision and SHA-256 payload hash.
        """
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ValueError("timestamp must be timezone-aware")
        if available_at.tzinfo is None or available_at.utcoffset() is None:
            raise ValueError("available_at must be timezone-aware")
        if not isinstance(source_timestamp_kind, str) or not source_timestamp_kind.strip():
            raise ValueError("source_timestamp_kind is required")
        if source_event_id_kind not in {"NATIVE_EVENT_ID", "DERIVED_ROW_KEY"}:
            raise ValueError("source_event_id_kind is not PIT-certifiable")
        candle_time = timestamp.astimezone(UTC)
        available = available_at.astimezone(UTC)
        key = (symbol.upper(), timeframe, candle_time.isoformat())
        with self._connect() as db:
            row = db.execute(
                """SELECT source_event_id, observed_at, received_at, timestamp_precision,
                          raw_payload_hash FROM candle_evidence
                   WHERE symbol=? AND timeframe=? AND timestamp=?""",
                key,
            ).fetchone()
            if row is None:
                raise KeyError("Candle does not exist")
            event_id, observed_text, received_text, precision, raw_hash = row
            if not event_id or not observed_text or not received_text or not precision:
                raise ValueError("Candle lacks required source provenance")
            if not isinstance(raw_hash, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", raw_hash):
                raise ValueError("Candle raw_payload_hash must be SHA-256 hex")
            observed = datetime.fromisoformat(observed_text).astimezone(UTC)
            received = datetime.fromisoformat(received_text).astimezone(UTC)
            if available < observed:
                raise ValueError("available_at precedes observed_at")
            if received < available:
                raise ValueError("received_at precedes available_at")
            values = (available.isoformat(), source_timestamp_kind.strip(), source_event_id_kind)
            old = db.execute(
                """SELECT available_at, source_timestamp_kind, source_event_id_kind
                   FROM candle_evidence WHERE symbol=? AND timeframe=? AND timestamp=?""",
                key,
            ).fetchone()
            if old[0] is not None and tuple(old) != values:
                raise DatasetConflictError("Conflicting immutable candle evidence")
            db.execute(
                """UPDATE candle_evidence SET available_at=?, source_timestamp_kind=?,
                          source_event_id_kind=?, evidence_status='RECORDED'
                   WHERE symbol=? AND timeframe=? AND timestamp=?""",
                (*values, *key),
            )

    def get_candle_evidence(self, symbol, timeframe, timestamp=None):
        """Return stored provenance sidecars; absent fields remain explicit NULLs."""
        query = """SELECT timestamp, source_event_id, source_event_id_kind, origin,
                          source_endpoint, observed_at, available_at, received_at,
                          timestamp_precision,
                          source_timestamp_kind, raw_payload_hash, evidence_status
                   FROM candle_evidence WHERE symbol=? AND timeframe=?"""
        args = [symbol.upper(), timeframe]
        if timestamp is not None:
            if timestamp.tzinfo is None or timestamp.utcoffset() is None:
                raise ValueError("timestamp must be timezone-aware")
            query += " AND timestamp=?"
            args.append(timestamp.astimezone(UTC).isoformat())
        query += " ORDER BY timestamp ASC"
        with self._connect() as db:
            rows = db.execute(query, args).fetchall()
        keys = (
            "timestamp",
            "source_event_id",
            "source_event_id_kind",
            "origin",
            "source_endpoint",
            "observed_at",
            "available_at",
            "received_at",
            "timestamp_precision",
            "source_timestamp_kind",
            "raw_payload_hash",
            "evidence_status",
        )
        return [dict(zip(keys, row, strict=True)) for row in rows]

    def get_observations(self, symbol, timeframe, *, limit=1000):
        """Return append-only acquisition provenance, newest observation first."""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer")
        with self._connect() as db:
            rows = db.execute(
                """SELECT timestamp,origin,source_event_id,received_at,processed_at,
                          timestamp_precision,timestamp_semantics,source_timezone,
                          source_clock,raw_payload_hash
                   FROM candle_evidence WHERE symbol=? AND timeframe=?
                   ORDER BY received_at DESC, processed_at DESC LIMIT ?""",
                (symbol.upper(), timeframe, limit),
            ).fetchall()
        keys = (
            "event_time",
            "source",
            "source_event_id",
            "received_at",
            "processed_at",
            "timestamp_precision",
            "timestamp_semantics",
            "source_timezone",
            "source_clock",
            "raw_payload_hash",
        )
        return [dict(zip(keys, row, strict=True)) for row in rows]

    def get_raw_payload_record(self, sha256: str) -> dict | None:
        """Load raw bytes and their immutable source metadata by content address."""
        if not isinstance(sha256, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", sha256):
            raise ValueError("sha256 must be a 64-character hexadecimal digest")
        with self._connect() as db:
            row = db.execute(
                """SELECT provider, endpoint, received_at, payload, byte_length
                   FROM raw_payload_archive WHERE sha256=?""",
                (sha256.lower(),),
            ).fetchone()
        if row is None:
            return None
        return {
            "provider": row[0],
            "endpoint": row[1],
            "received_at": row[2],
            "payload": bytes(row[3]),
            "byte_length": row[4],
        }

    def get_raw_payload(self, sha256: str) -> bytes | None:
        """Load immutable raw HTTP response bytes by their content address."""
        record = self.get_raw_payload_record(sha256)
        return record["payload"] if record is not None else None

    def manifest(self, symbol, timeframe):
        with self._connect() as db:
            row = db.execute(
                """SELECT COUNT(*), MIN(timestamp), MAX(timestamp),
                          COUNT(DISTINCT source)
                   FROM candles WHERE symbol=? AND timeframe=?""",
                (symbol.upper(), timeframe),
            ).fetchone()
            sources = db.execute(
                """SELECT DISTINCT source FROM candles
                   WHERE symbol=? AND timeframe=? ORDER BY source""",
                (symbol.upper(), timeframe),
            ).fetchall()
        return {
            "symbol": symbol.upper(),
            "timeframe": timeframe,
            "count": row[0],
            "first_timestamp": row[1],
            "last_timestamp": row[2],
            "sources": [item[0] for item in sources],
        }
