"""Validated, idempotent OHLCV storage with explicit quote-unit lineage."""
from __future__ import annotations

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
