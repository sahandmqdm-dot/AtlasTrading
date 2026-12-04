#!/usr/bin/env python3
"""Continuously persist closed Bitget USDT-perpetual candles for forward L2 replay."""
from __future__ import annotations

import argparse
import fcntl
import json
import signal
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas.market_data.bitget import BitgetMarketDataProvider
from atlas.research.ohlcv_store import OHLCVDatasetStore
from atlas.operations.storage_health import storage_health

STOP = False
TIMEFRAME_SECONDS = {"1m": 60, "5m": 300, "15m": 900}
CANDLE_FINALIZATION_GRACE_SECONDS = 120


def _stop(_signum, _frame):
    global STOP
    STOP = True


def collect_symbol(provider, store, symbol: str, *, timeframe: str = "15m", now: datetime | None = None) -> dict:
    if timeframe not in TIMEFRAME_SECONDS:
        raise ValueError("timeframe must be one of 1m, 5m or 15m")
    now = now or datetime.now(UTC)
    rows = provider.fetch_ohlcv(symbol, timeframe, limit=200)
    # Delay research persistence by two minutes so exchange-side candle revisions
    # do not contaminate the point-in-time archive immediately after bar close.
    closed = [row for row in rows if row.timestamp + timedelta(seconds=TIMEFRAME_SECONDS[timeframe])
              <= now - timedelta(seconds=CANDLE_FINALIZATION_GRACE_SECONDS)]
    added, conflicts = store.add_candles_resilient(closed)
    latest = max((row.timestamp for row in closed), default=None)
    return {
        "symbol": symbol,
        "fetched": len(rows),
        "closed": len(closed),
        "inserted": added,
        "conflict_count": len(conflicts),
        "conflict_timestamps": conflicts[:20],
        "latest_closed": latest.isoformat() if latest else None,
        "source": "bitget",
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--symbols", default="BTCUSDT,ETHUSDT,SOLUSDT,XRPUSDT,DOGEUSDT")
    ap.add_argument("--interval-seconds", type=float, default=60)
    ap.add_argument("--timeframe", choices=tuple(TIMEFRAME_SECONDS), default="15m")
    ap.add_argument("--database", default=str(ROOT / "runtime/state/research_90d_clean.sqlite3"))
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args()
    if args.interval_seconds < 15:
        ap.error("interval must be >=15 seconds")
    capacity = storage_health(ROOT)
    if not capacity["research_writes_allowed"]:
        print(json.dumps({"status": "paused", "reason": "STORAGE_CAPACITY_GUARD", "storage": capacity}), flush=True)
        return 4
    symbols = sorted({s.strip().upper() for s in args.symbols.split(",") if s.strip()})
    if not symbols:
        ap.error("at least one symbol is required")
    for symbol in symbols:
        BitgetMarketDataProvider._symbol(symbol)
    lock_path = ROOT / f"runtime/state/bitget-futures-bars-{args.timeframe}.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps({"status": "already_running"}), flush=True)
            return 3
        provider = BitgetMarketDataProvider(timeout_seconds=8)
        store = OHLCVDatasetStore(args.database)
        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
        while not STOP:
            capacity = storage_health(ROOT)
            if not capacity["research_writes_allowed"]:
                print(json.dumps({"status": "paused", "reason": "STORAGE_CAPACITY_GUARD", "storage": capacity}), flush=True)
                return 4
            started = time.monotonic()
            results = []
            for symbol in symbols:
                try:
                    result = collect_symbol(provider, store, symbol, timeframe=args.timeframe)
                    results.append({"status": "degraded" if result["conflict_count"] else "ok", **result})
                except Exception as exc:
                    results.append({"status": "error", "symbol": symbol,
                                    "error": type(exc).__name__, "detail": str(exc)[:180]})
            print(json.dumps({"captured_at": datetime.now(UTC).isoformat(),
                              "timeframe": args.timeframe, "database": args.database,
                              "results": results}, separators=(",", ":")), flush=True)
            if args.once:
                return 0 if all(r["status"] == "ok" for r in results) else 1
            time.sleep(max(1, args.interval_seconds - (time.monotonic() - started)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
