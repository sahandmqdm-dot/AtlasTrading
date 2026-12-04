#!/usr/bin/env python3
"""Capture timestamped Bitget USDT-perpetual L2 REST snapshots (public, read-only)."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import signal
import sqlite3
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas.market_data.bitget import BitgetMarketDataProvider
from atlas.research.ohlcv_store import OHLCVDatasetStore

STOP = False
SOURCE = "bitget_linear"


def _stop(_signum, _frame):
    global STOP
    STOP = True


def init_metadata(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path, timeout=10) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("""CREATE TABLE IF NOT EXISTS futures_l2_snapshot_metadata (
            symbol TEXT NOT NULL,
            exchange_ts TEXT NOT NULL,
            receive_ts TEXT NOT NULL,
            source TEXT NOT NULL,
            processing_ts TEXT NOT NULL,
            snapshot_mode TEXT NOT NULL,
            sequence_quality TEXT NOT NULL,
            exchange_age_seconds REAL NOT NULL,
            market_scope TEXT NOT NULL,
            execution_authorized INTEGER NOT NULL CHECK(execution_authorized IN (0,1)),
            PRIMARY KEY(symbol, exchange_ts, source)
        )""")
        db.execute("""CREATE INDEX IF NOT EXISTS idx_futures_l2_meta_lookup
            ON futures_l2_snapshot_metadata(symbol,source,exchange_ts,execution_authorized)""")


def capture_one(provider, store, db_path: Path, symbol: str, depth: int,
                *, max_age_seconds: float = 10.0) -> dict:
    request_started_ts = datetime.now(UTC)
    raw = provider.fetch_order_book(symbol, limit=depth)
    receive_ts = datetime.now(UTC)
    processing_ts = datetime.now(UTC)
    try:
        exchange_ms = int(raw["ts"])
        exchange_ts = datetime.fromtimestamp(exchange_ms / 1000, tz=UTC)
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"invalid exchange timestamp: {exc}") from exc
    age = (receive_ts - exchange_ts).total_seconds()
    if age < 0 or age > max_age_seconds:
        raise ValueError(f"snapshot timestamp outside freshness bounds: age={age:.3f}s")
    row = {
        "symbol": symbol.upper(),
        "timestamp": exchange_ts,
        "source": SOURCE,
        "bids": raw["bids"],
        "asks": raw["asks"],
    }
    # Store validates depth, ordering, duplicates, finite positive sizes and uncrossed book.
    inserted = store.add_order_book_l2_snapshot(row)
    metadata = (
        symbol.upper(), exchange_ts.isoformat(), receive_ts.isoformat(), SOURCE,
        processing_ts.isoformat(), "ATOMIC_REST_FULL_SNAPSHOT",
        "NOT_APPLICABLE_TO_ATOMIC_SNAPSHOT_NO_DELTA_STREAM",
        float(age), "FUTURES_LINEAR_USDT_PERPETUAL", 1,
    )
    with sqlite3.connect(db_path, timeout=10) as db:
        old = db.execute(
            "SELECT snapshot_mode, sequence_quality, exchange_age_seconds, market_scope, execution_authorized "
            "FROM futures_l2_snapshot_metadata WHERE symbol=? AND exchange_ts=? AND source=?",
            (symbol.upper(), exchange_ts.isoformat(), SOURCE),
        ).fetchone()
        if old is not None:
            # A repeated exchange timestamp is the same snapshot identity. Do not silently
            # replace its provenance or upgrade a previously rejected record.
            if old[0:2] != metadata[5:7] or old[3:] != metadata[8:10]:
                raise ValueError("conflicting provenance for existing futures L2 snapshot")
        else:
            db.execute("""INSERT INTO futures_l2_snapshot_metadata
                (symbol,exchange_ts,receive_ts,source,processing_ts,snapshot_mode,
                 sequence_quality,exchange_age_seconds,market_scope,execution_authorized)
                VALUES(?,?,?,?,?,?,?,?,?,?)""", metadata)
    return {
        "symbol": symbol.upper(), "source": SOURCE, "exchange_ts": exchange_ts.isoformat(),
        "request_started_ts": request_started_ts.isoformat(),
        "receive_ts": receive_ts.isoformat(), "age_seconds": round(age, 3),
        "depth_per_side": min(len(raw["bids"]), len(raw["asks"])),
        "persisted": bool(inserted), "execution_authorized": True,
        "snapshot_mode": "ATOMIC_REST_FULL_SNAPSHOT",
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--symbols", default="BTCUSDT,ETHUSDT,SOLUSDT")
    ap.add_argument("--interval-seconds", type=float, default=10)
    ap.add_argument("--depth", type=int, default=50)
    ap.add_argument("--max-age-seconds", type=float, default=10)
    ap.add_argument("--database", default=os.environ.get(
        "ATLAS_RESEARCH_DB", str(ROOT / "runtime/state/research_90d_clean.sqlite3")))
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args()
    if args.interval_seconds < 3 or not 1 <= args.depth <= 150 or not 0 < args.max_age_seconds <= 30:
        ap.error("interval >=3s, depth 1..150 and max-age 0..30s required")
    symbols = sorted({s.strip().upper() for s in args.symbols.split(",") if s.strip()})
    if not symbols:
        ap.error("at least one symbol is required")
    for symbol in symbols:
        BitgetMarketDataProvider._symbol(symbol)
    db_path = Path(args.database)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = ROOT / "runtime/state/bitget-futures-l2.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps({"status": "already_running"}), flush=True)
            return 3
        init_metadata(db_path)
        provider = BitgetMarketDataProvider(timeout_seconds=8)
        store = OHLCVDatasetStore(db_path)
        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
        while not STOP:
            started = time.monotonic()
            results = []
            for symbol in symbols:
                try:
                    results.append({"status": "ok", **capture_one(
                        provider, store, db_path, symbol, args.depth,
                        max_age_seconds=args.max_age_seconds)})
                except Exception as exc:
                    results.append({"status": "error", "symbol": symbol,
                                    "error": type(exc).__name__, "detail": str(exc)[:180]})
            print(json.dumps({"captured_at": datetime.now(UTC).isoformat(),
                              "database": str(db_path), "results": results},
                             separators=(",", ":")), flush=True)
            if args.once:
                return 0 if all(r["status"] == "ok" for r in results) else 1
            time.sleep(max(0.5, args.interval_seconds - (time.monotonic() - started)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
