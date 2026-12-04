"""Deterministic, immutable provenance snapshots for historical OHLCV datasets.

This module is research-only: it never fetches data or interacts with exchanges.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterable, Any

from atlas.market_data.base import OHLCV
from atlas.trading.backtest import _timeframe_seconds


SCHEMA_VERSION = "ohlcv-snapshot-v1"


def _decimal(value: Decimal) -> str:
    try:
        number = Decimal(value)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("OHLCV values must be valid decimals") from exc
    if not number.is_finite():
        raise ValueError("OHLCV values must be finite")
    return format(number.normalize(), "f")


def _utc_timestamp(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Candle timestamps must be timezone-aware")
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def build_dataset_snapshot(candles: Iterable[OHLCV], *, retrieved_at: datetime | None = None) -> dict[str, Any]:
    """Build a content-addressed snapshot; retrieval time is provenance, not hash input."""
    rows = list(candles)
    if not rows:
        raise ValueError("Cannot snapshot an empty OHLCV dataset")
    symbol = str(rows[0].symbol).strip().upper()
    timeframe = str(rows[0].timeframe).strip().lower()
    source = str(rows[0].source).strip().lower()
    if not symbol or not timeframe or not source:
        raise ValueError("Symbol, timeframe and source are required")
    interval = _timeframe_seconds(timeframe)
    normalized = []
    for candle in rows:
        if candle.symbol.strip().upper() != symbol or candle.timeframe.strip().lower() != timeframe:
            raise ValueError("A snapshot must contain exactly one symbol and timeframe")
        if candle.source.strip().lower() != source:
            raise ValueError("A snapshot must contain candles from exactly one source")
        stamp = candle.timestamp
        timestamp = _utc_timestamp(stamp)
        epoch = stamp.astimezone(UTC).timestamp()
        if epoch % interval != 0:
            raise ValueError(f"Candle timestamp is not aligned to {timeframe}")
        o, h, low, c, volume = (_decimal(v) for v in (candle.open, candle.high, candle.low, candle.close, candle.volume))
        od, hd, ld, cd, vd = map(Decimal, (o, h, low, c, volume))
        if min(od, hd, ld, cd) <= 0 or vd < 0:
            raise ValueError("Prices must be positive and volume non-negative")
        if hd < max(od, cd, ld) or ld > min(od, cd, hd):
            raise ValueError("Inconsistent OHLC bounds")
        normalized.append({"timestamp": timestamp, "open": o, "high": h, "low": low, "close": c, "volume": volume})
    normalized.sort(key=lambda row: row["timestamp"])
    stamps = [row["timestamp"] for row in normalized]
    if len(set(stamps)) != len(stamps):
        raise ValueError("Duplicate candle timestamps are not permitted in a snapshot")
    gaps = []
    for previous, current in zip(normalized, normalized[1:]):
        prev_epoch = datetime.fromisoformat(previous["timestamp"].replace("Z", "+00:00")).timestamp()
        curr_epoch = datetime.fromisoformat(current["timestamp"].replace("Z", "+00:00")).timestamp()
        missing = int((curr_epoch - prev_epoch) // interval) - 1
        if missing > 0:
            gaps.append({"after": previous["timestamp"], "before": current["timestamp"], "missing_bars": missing})
    content = {"schema": SCHEMA_VERSION, "symbol": symbol, "timeframe": timeframe, "source": source, "candles": normalized}
    encoded = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    dataset_hash = hashlib.sha256(encoded).hexdigest()
    received = retrieved_at or datetime.now(UTC)
    received_iso = _utc_timestamp(received)
    return {
        "schema_version": SCHEMA_VERSION,
        "dataset_id": f"{symbol}:{timeframe}:{dataset_hash[:16]}",
        "dataset_hash": dataset_hash,
        "content": content,
        "symbol": symbol,
        "timeframe": timeframe,
        "source": source,
        "retrieved_at": received_iso,
        "count": len(normalized),
        "first_timestamp": stamps[0],
        "last_timestamp": stamps[-1],
        "gap_count": sum(gap["missing_bars"] for gap in gaps),
        "gaps": gaps,
    }


class DatasetSnapshotRegistry:
    """Append-only SQLite store for immutable dataset provenance manifests."""

    def __init__(self, database_path: str | Path):
        self.database_path = str(database_path)
        if self.database_path != ":memory:":
            Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS dataset_snapshots (
                dataset_hash TEXT PRIMARY KEY,
                content_manifest_json TEXT NOT NULL,
                first_registered_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
            )""")

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=10.0)
        db.execute("PRAGMA busy_timeout=10000")
        return db

    def register(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(snapshot, dict) or not isinstance(snapshot.get("dataset_hash"), str):
            raise TypeError("snapshot must be a dataset snapshot manifest")
        expected = build_manifest_hash(snapshot)
        if expected != snapshot["dataset_hash"]:
            raise ValueError("snapshot content hash is invalid")
        encoded = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), allow_nan=False)
        with self._connect() as db:
            db.execute("INSERT OR IGNORE INTO dataset_snapshots(dataset_hash,content_manifest_json) VALUES (?,?)", (expected, encoded))
            row = db.execute("SELECT content_manifest_json,first_registered_at FROM dataset_snapshots WHERE dataset_hash=?", (expected,)).fetchone()
        stored = json.loads(row[0])
        # retrieved_at is not content identity; same content can be observed again later.
        if stored["dataset_hash"] != snapshot["dataset_hash"]:
            raise ValueError("registered snapshot hash mismatch")
        return {"manifest": stored, "first_registered_at": row[1], "already_registered": stored["retrieved_at"] != snapshot["retrieved_at"]}

    def require_registered(self, dataset_hash: str) -> dict[str, Any]:
        """Return verified manifest or fail closed for an unknown content hash."""
        if not isinstance(dataset_hash, str) or len(dataset_hash) != 64 or any(
            ch not in "0123456789abcdef" for ch in dataset_hash.lower()
        ):
            raise ValueError("dataset_hash must be a SHA-256 digest")
        result = self.get(dataset_hash)
        if result is None:
            raise KeyError("dataset snapshot is not registered")
        manifest = result["manifest"]
        if build_manifest_hash(manifest) != dataset_hash.lower():
            raise ValueError("registered dataset snapshot failed integrity verification")
        return result

    def get(self, dataset_hash: str) -> dict[str, Any] | None:
        with self._connect() as db:
            row = db.execute("SELECT content_manifest_json,first_registered_at FROM dataset_snapshots WHERE dataset_hash=?", (dataset_hash.lower(),)).fetchone()
        if row is None:
            return None
        return {"manifest": json.loads(row[0]), "first_registered_at": row[1]}


def build_manifest_hash(snapshot: dict[str, Any]) -> str:
    """Rebuild and verify every derived field, not just the embedded content digest."""
    if not isinstance(snapshot, dict):
        raise TypeError("snapshot must be a dictionary")
    required = {"schema_version", "dataset_id", "content", "dataset_hash", "symbol", "timeframe", "source", "retrieved_at", "count", "first_timestamp", "last_timestamp", "gap_count", "gaps"}
    if set(snapshot) != required:
        raise ValueError("snapshot manifest schema is incomplete or contains unknown fields")
    content = snapshot.get("content")
    if not isinstance(content, dict) or set(content) != {"schema", "symbol", "timeframe", "source", "candles"}:
        raise ValueError("snapshot content is missing or has an invalid schema")
    if content.get("schema") != SCHEMA_VERSION or not isinstance(content.get("candles"), list):
        raise ValueError("unsupported or malformed snapshot content")
    try:
        candles = [
            OHLCV(
                timestamp=datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")),
                open=Decimal(row["open"]), high=Decimal(row["high"]),
                low=Decimal(row["low"]), close=Decimal(row["close"]),
                volume=Decimal(row["volume"]), symbol=content["symbol"],
                timeframe=content["timeframe"], source=content["source"],
            )
            for row in content["candles"]
            if isinstance(row, dict) and set(row) == {"timestamp", "open", "high", "low", "close", "volume"}
        ]
    except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
        raise ValueError("snapshot contains malformed candle data") from exc
    if len(candles) != len(content["candles"]):
        raise ValueError("snapshot contains malformed candle rows")
    try:
        retrieved_at = datetime.fromisoformat(snapshot["retrieved_at"].replace("Z", "+00:00"))
        rebuilt = build_dataset_snapshot(candles, retrieved_at=retrieved_at)
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("snapshot metadata or candle content does not match a valid snapshot") from exc
    # Retrieval time is provenance and is checked for valid timezone, but not content identity.
    for key in required - {"retrieved_at"}:
        if rebuilt[key] != snapshot[key]:
            raise ValueError(f"snapshot derived field {key!r} does not match candle content")
    return rebuilt["dataset_hash"]
