"""Validated, idempotent OHLCV storage with explicit quote-unit lineage."""
from __future__ import annotations

import hashlib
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
                    source TEXT NOT NULL,
                    quote_unit TEXT NOT NULL DEFAULT 'UNKNOWN',
                    source_price_unit TEXT NOT NULL DEFAULT 'UNKNOWN',
                    normalization TEXT NOT NULL DEFAULT 'LEGACY_UNVERIFIED',
                    PRIMARY KEY(symbol, timeframe, timestamp)
                )"""
            )
            existing = {row[1] for row in db.execute("PRAGMA table_info(candles)")}
            for column, definition in (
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
                """CREATE TABLE IF NOT EXISTS candle_observations(
                    observation_id TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    event_time TEXT NOT NULL,
                    source TEXT NOT NULL,
                    source_event_id TEXT,
                    received_at TEXT,
                    processed_at TEXT,
                    timestamp_precision TEXT,
                    timestamp_semantics TEXT NOT NULL,
                    source_timezone TEXT NOT NULL,
                    source_clock TEXT NOT NULL,
                    raw_payload_hash TEXT
                )"""
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_candle_observations_lookup "
                "ON candle_observations(symbol,timeframe,event_time,source)"
            )

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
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
                    """SELECT open, high, low, close, volume, source, quote_unit,
                              source_price_unit, normalization
                       FROM candles
                       WHERE symbol=? AND timeframe=? AND timestamp=?""",
                    key,
                ).fetchone()
                if old:
                    if tuple(old) != value[3:]:
                        raise DatasetConflictError(
                            f"Stored candle conflict at {key[2]}"
                        )
                    continue
                db.execute(
                    """INSERT INTO candles(
                        symbol, timeframe, timestamp, open, high, low, close, volume,
                        source, quote_unit, source_price_unit, normalization
                    ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    value,
                )
                added += 1
            # Keep each acquisition's provenance separately from the canonical
            # candle row; repeated polls never overwrite the first observation.
            for item in rows:
                event_time = item.timestamp.astimezone(UTC).isoformat()
                received_at = (
                    item.received_at.astimezone(UTC).isoformat()
                    if item.received_at is not None and item.received_at.tzinfo is not None
                    else (item.received_at.isoformat() if item.received_at is not None else None)
                )
                processed_at = (
                    item.processed_at.astimezone(UTC).isoformat()
                    if item.processed_at is not None and item.processed_at.tzinfo is not None
                    else (item.processed_at.isoformat() if item.processed_at is not None else None)
                )
                identity = "|".join((
                    item.symbol.upper(), item.timeframe, event_time, item.source,
                    item.source_event_id or "", received_at or "", processed_at or "",
                    item.raw_payload_hash or "",
                ))
                observation_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()
                db.execute(
                    """INSERT OR IGNORE INTO candle_observations(
                        observation_id,symbol,timeframe,event_time,source,source_event_id,
                        received_at,processed_at,timestamp_precision,timestamp_semantics,
                        source_timezone,source_clock,raw_payload_hash
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        observation_id, item.symbol.upper(), item.timeframe, event_time,
                        item.source, item.source_event_id, received_at, processed_at,
                        item.timestamp_precision, item.timestamp_semantics,
                        item.source_timezone, item.source_clock, item.raw_payload_hash,
                    ),
                )
        return added

    def get_candles(self, symbol, timeframe, limit=None):
        query = """SELECT timestamp, open, high, low, close, volume, source,
                          quote_unit, source_price_unit, normalization
                   FROM candles
                   WHERE symbol=? AND timeframe=?
                   ORDER BY timestamp ASC"""
        args = [symbol.upper(), timeframe]
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
                raise ValueError("limit must be positive integer")
            query = """SELECT * FROM (
                           SELECT timestamp, open, high, low, close, volume, source,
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
                source,
                quote_unit,
                source_price_unit,
                normalization,
            ) in rows
        ]

    def get_observations(self, symbol, timeframe, *, limit=1000):
        """Return append-only acquisition provenance, newest observation first."""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer")
        with self._connect() as db:
            rows = db.execute(
                """SELECT event_time,source,source_event_id,received_at,processed_at,
                          timestamp_precision,timestamp_semantics,source_timezone,
                          source_clock,raw_payload_hash
                   FROM candle_observations
                   WHERE symbol=? AND timeframe=?
                   ORDER BY received_at DESC, processed_at DESC LIMIT ?""",
                (symbol.upper(), timeframe, limit),
            ).fetchall()
        keys = (
            "event_time", "source", "source_event_id", "received_at", "processed_at",
            "timestamp_precision", "timestamp_semantics", "source_timezone",
            "source_clock", "raw_payload_hash",
        )
        return [dict(zip(keys, row, strict=True)) for row in rows]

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
