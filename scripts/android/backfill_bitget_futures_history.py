#!/usr/bin/env python3
"""Backfill closed Bitget USDT-perpetual candles over a bounded historical window."""
from __future__ import annotations

import argparse
import fcntl
import json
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

TIMEFRAME_SECONDS = {"1m": 60, "5m": 300, "15m": 900}
HISTORICAL_CLOSE_GRACE_SECONDS = 120


def backfill_symbol(provider, store, symbol: str, *, timeframe: str = "1m",
                    hours: int = 168, now: datetime | None = None,
                    page_size: int = 200, page_pause: float = 0.10,
                    max_pages: int = 1000) -> dict:
    """Fetch backward with strict cursor progress; persist only closed in-window bars."""
    if timeframe not in TIMEFRAME_SECONDS:
        raise ValueError("timeframe must be one of 1m, 5m or 15m")
    if isinstance(hours, bool) or not isinstance(hours, int) or not 1 <= hours <= 2160:
        raise ValueError("hours must be an integer from 1 to 2160")
    if not 1 <= page_size <= 200 or page_pause < 0 or max_pages < 1:
        raise ValueError("invalid pagination limits")
    now = now or datetime.now(UTC)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    now = now.astimezone(UTC)
    interval = TIMEFRAME_SECONDS[timeframe]
    cutoff = now - timedelta(hours=hours)
    cursor_ms = int(now.timestamp() * 1000)
    seen: set[datetime] = set()
    inserted = pages = 0
    oldest_seen = newest_seen = None
    conflict_timestamps: set[str] = set()
    stop_reason = "WINDOW_COMPLETE"

    while pages < max_pages:
        rows = provider.fetch_ohlcv(
            symbol, timeframe, limit=page_size,
            end_time_ms=cursor_ms, historical=True,
        )
        pages += 1
        if not rows:
            stop_reason = "SOURCE_EXHAUSTED"
            break
        ordered = sorted(rows, key=lambda row: row.timestamp)
        timestamps = [row.timestamp.astimezone(UTC) for row in ordered]
        if len(set(timestamps)) != len(timestamps):
            raise RuntimeError(f"duplicate timestamps returned by source for {symbol}")
        oldest = timestamps[0]
        if int(oldest.timestamp() * 1000) >= cursor_ms:
            raise RuntimeError(f"historical cursor made no backward progress for {symbol}")
        page_rows = []
        prequarantined = store.quarantined_candle_timestamps(
            symbol, timeframe, "bitget", timestamps
        )
        for row, stamp in zip(ordered, timestamps):
            if stamp < cutoff or stamp + timedelta(seconds=interval) > now - timedelta(seconds=HISTORICAL_CLOSE_GRACE_SECONDS):
                continue
            if stamp.isoformat() in prequarantined or stamp in seen:
                continue
            seen.add(stamp)
            page_rows.append(row)
            oldest_seen = stamp if oldest_seen is None else min(oldest_seen, stamp)
            newest_seen = stamp if newest_seen is None else max(newest_seen, stamp)
        if page_rows:
            page_inserted, page_conflicts = store.add_candles_resilient(page_rows)
            inserted += page_inserted
            for conflict in page_conflicts:
                conflict_timestamps.add(conflict)
                seen.discard(datetime.fromisoformat(conflict).astimezone(UTC))
        if oldest <= cutoff or len(rows) < page_size:
            stop_reason = "WINDOW_COMPLETE" if oldest <= cutoff else "SOURCE_EXHAUSTED"
            break
        cursor_ms = int(oldest.timestamp() * 1000)
        if page_pause:
            time.sleep(page_pause)
    else:
        stop_reason = "MAX_PAGES_REACHED"

    ordered_seen = sorted(seen)
    oldest_seen = ordered_seen[0] if ordered_seen else None
    newest_seen = ordered_seen[-1] if ordered_seen else None
    gap_count = sum(
        max(0, int((right - left).total_seconds() // interval) - 1)
        for left, right in zip(ordered_seen, ordered_seen[1:])
    )
    expected = max(1, int(hours * 3600 // interval))
    return {
        "symbol": symbol.upper(), "timeframe": timeframe, "source": "bitget",
        "requested_hours": hours, "expected_bars": expected,
        "unique_closed_bars": len(seen), "inserted_bars": inserted,
        "coverage_pct": round(min(100.0, len(seen) / expected * 100), 2),
        "gap_count": gap_count, "conflict_count": len(conflict_timestamps),
        "conflict_timestamps": sorted(conflict_timestamps)[:20],
        "pages": pages, "stop_reason": stop_reason,
        "oldest": oldest_seen.isoformat() if oldest_seen else None,
        "newest": newest_seen.isoformat() if newest_seen else None,
        "execution_authorized": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbols", default="BTCUSDT,ETHUSDT,SOLUSDT,XRPUSDT,DOGEUSDT")
    parser.add_argument("--timeframes", default="1m,15m")
    parser.add_argument("--hours", type=int, default=168)
    parser.add_argument("--database", default=str(ROOT / "runtime/state/research_90d_clean.sqlite3"))
    parser.add_argument("--page-pause", type=float, default=0.10)
    parser.add_argument("--max-pages", type=int, default=1000)
    args = parser.parse_args()
    symbols = sorted({item.strip().upper() for item in args.symbols.split(",") if item.strip()})
    timeframes = [item.strip() for item in args.timeframes.split(",") if item.strip()]
    if not symbols or not timeframes or any(tf not in TIMEFRAME_SECONDS for tf in timeframes):
        parser.error("provide symbols and timeframes from 1m,5m,15m")
    if not 1 <= args.hours <= 2160 or args.page_pause < 0 or args.max_pages < 1:
        parser.error("invalid hours, page pause or max pages")
    for symbol in symbols:
        BitgetMarketDataProvider._symbol(symbol)
    capacity = storage_health(ROOT)
    if not capacity["research_writes_allowed"]:
        print(json.dumps({"status": "paused", "reason": "STORAGE_CAPACITY_GUARD"}), flush=True)
        return 4

    lock_path = ROOT / "runtime/state/bitget-historical-backfill.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps({"status": "already_running"}), flush=True)
            return 3
        provider = BitgetMarketDataProvider(timeout_seconds=12)
        store = OHLCVDatasetStore(args.database)
        reports = []
        failed = False
        for timeframe in timeframes:
            for symbol in symbols:
                try:
                    report = backfill_symbol(
                        provider, store, symbol, timeframe=timeframe, hours=args.hours,
                        page_pause=args.page_pause, max_pages=args.max_pages,
                    )
                    reports.append({"status": "degraded" if report["conflict_count"] else "ok", **report})
                    failed = failed or bool(report["conflict_count"])
                except Exception as exc:
                    failed = True
                    reports.append({"status": "error", "symbol": symbol,
                                    "timeframe": timeframe, "error": type(exc).__name__,
                                    "detail": str(exc)[:180], "execution_authorized": False})
        print(json.dumps({"completed_at": datetime.now(UTC).isoformat(),
                          "database": args.database, "reports": reports},
                         separators=(",", ":")), flush=True)
        return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
