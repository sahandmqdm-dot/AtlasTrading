#!/usr/bin/env python3
"""Collect source-separated realized Futures funding settlements (paper research only)."""
from __future__ import annotations

import argparse
import json
import signal
import time
import sys
from pathlib import Path
from datetime import UTC, datetime

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from atlas.market_data.bitget import BitgetMarketDataProvider
from atlas.market_data.bybit import BybitMarketDataProvider
from atlas.research.ohlcv_store import OHLCVDatasetStore
from atlas.operations.storage_health import storage_health


DEFAULT_SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT")
_STOP = False


def _stop(_signum, _frame):
    global _STOP
    _STOP = True


def collect_once(store, symbols, venues=("bitget", "bybit")):
    """Fetch each venue independently; one provider failure never suppresses another."""
    reports = []
    for venue in venues:
        for symbol in symbols:
            received_at = datetime.now(UTC)
            try:
                if venue == "bitget":
                    provider = BitgetMarketDataProvider(timeout_seconds=12)
                    rows = provider.fetch_funding_rate_history(
                        symbol, page_size=100, page_no=1
                    )
                elif venue == "bybit":
                    provider = BybitMarketDataProvider(
                        market_type="linear", timeout_seconds=12
                    )
                    history = provider.fetch_funding_rate_history(symbol, limit=200)
                    rows = [
                        {
                            "symbol": symbol,
                            "timestamp": datetime.fromisoformat(ts).astimezone(UTC),
                            "funding_rate": rate,
                            "source": "bybit",
                        }
                        for ts, rate in history.items()
                    ]
                else:
                    raise ValueError(f"Unsupported funding venue: {venue}")

                normalized = [
                    {**row, "source": venue, "receive_ts": received_at}
                    for row in rows
                ]
                added = store.add_funding_rates(normalized) if normalized else 0
                reports.append({
                    "venue": venue, "symbol": symbol, "status": "ok",
                    "fetched": len(normalized), "added": added,
                    "duplicates": len(normalized) - added,
                    "received_at": received_at.isoformat(),
                })
            except Exception as exc:  # provider failures are isolated and reported
                reports.append({
                    "venue": venue, "symbol": symbol, "status": "error",
                    "error": f"{type(exc).__name__}: {exc}",
                    "received_at": received_at.isoformat(),
                })
    return reports


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="runtime/state/research_90d_clean.sqlite3")
    parser.add_argument("--symbols", nargs="+", default=list(DEFAULT_SYMBOLS))
    parser.add_argument("--venues", nargs="+", choices=("bitget", "bybit"),
                        default=["bitget", "bybit"])
    parser.add_argument("--interval-seconds", type=int, default=3600)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if args.interval_seconds < 300:
        parser.error("--interval-seconds must be >= 300")

    capacity = storage_health(PROJECT_ROOT)
    if not capacity["research_writes_allowed"]:
        print(json.dumps({"status": "paused", "reason": "STORAGE_CAPACITY_GUARD", "storage": capacity}), flush=True)
        return 4
    store = OHLCVDatasetStore(args.db)
    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    while not _STOP:
        capacity = storage_health(PROJECT_ROOT)
        if not capacity["research_writes_allowed"]:
            print(json.dumps({"status": "paused", "reason": "STORAGE_CAPACITY_GUARD", "storage": capacity}), flush=True)
            return 4
        started = time.monotonic()
        reports = collect_once(store, args.symbols, tuple(args.venues))
        print(json.dumps({
            "cycle_at": datetime.now(UTC).isoformat(),
            "reports": reports,
            "funding_manifests": {
                symbol: store.funding_manifest(symbol) for symbol in args.symbols
            },
        }, sort_keys=True), flush=True)
        if args.once:
            break
        remaining = max(0.0, args.interval_seconds - (time.monotonic() - started))
        deadline = time.monotonic() + remaining
        while not _STOP and time.monotonic() < deadline:
            time.sleep(min(1.0, deadline - time.monotonic()))


if __name__ == "__main__":
    raise SystemExit(main())
