#!/usr/bin/env python3
"""Read-only Bitget top-of-book recorder for forward paper/research execution costs."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
import sys
sys.path.insert(0, str(ROOT))

from atlas.market_data.bitget import BitgetMarketDataProvider
from atlas.research.ohlcv_store import OHLCVDatasetStore


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbols", nargs="+", default=["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT"])
    parser.add_argument("--interval-seconds", type=float, default=30.0)
    parser.add_argument("--cycles", type=int, default=0, help="0 means run until interrupted")
    parser.add_argument("--depth", type=int, default=50)
    parser.add_argument("--max-consecutive-failed-cycles", type=int, default=10)
    parser.add_argument("--log-file", default=None, help="Append one JSON record per cycle")
    parser.add_argument("--state-file", default=None, help="Atomically updated collector heartbeat")
    args = parser.parse_args()
    if args.interval_seconds < 5 or args.interval_seconds > 3600:
        parser.error("--interval-seconds must be between 5 and 3600")
    if args.cycles < 0 or not 1 <= args.depth <= 150 or args.max_consecutive_failed_cycles < 1:
        parser.error("--cycles must be >=0, depth 1..150, and failure limit >=1")
    db_path = Path(os.environ.get("ATLAS_RESEARCH_DB", str(ROOT / "runtime/state/research_ohlcv.sqlite3"))).expanduser()
    state_dir = ROOT / "runtime/state/execution_costs"
    state_dir.mkdir(parents=True, exist_ok=True)
    log_path = Path(args.log_file).expanduser() if args.log_file else state_dir / "collector.jsonl"
    state_path = Path(args.state_file).expanduser() if args.state_file else state_dir / "collector_state.json"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = state_dir / "collector.lock"
    lock_handle = lock_path.open("a+")
    try:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(json.dumps({"status": "already_running", "lock_file": str(lock_path)}), flush=True)
        return 3
    store = OHLCVDatasetStore(db_path)
    provider = BitgetMarketDataProvider(timeout_seconds=12)
    cycle = 0
    consecutive_failed_cycles = 0
    started_at = datetime.now(UTC).isoformat()
    try:
        while args.cycles == 0 or cycle < args.cycles:
            started = time.monotonic()
            results = []
            for symbol in args.symbols:
                try:
                    row = provider.fetch_order_book_snapshot(symbol, limit=args.depth)
                    added = store.add_order_book_snapshot(row)
                    results.append({"symbol": symbol, "timestamp": row["timestamp"].isoformat(),
                                    "spread_bps": row["spread_bps"], "added": added, "status": "ok"})
                except Exception as exc:  # continue collecting other symbols on transient provider failures
                    results.append({"symbol": symbol, "status": "error", "error": str(exc)[:240]})
            cycle += 1
            successes = sum(item["status"] == "ok" for item in results)
            failures = len(results) - successes
            consecutive_failed_cycles = consecutive_failed_cycles + 1 if successes == 0 else 0
            record = {
                "cycle": cycle, "provider": "bitget", "database": str(db_path),
                "started_at": started_at, "updated_at": datetime.now(UTC).isoformat(),
                "pid": os.getpid(), "interval_seconds": args.interval_seconds,
                "success_count": successes, "failure_count": failures,
                "consecutive_failed_cycles": consecutive_failed_cycles,
                "results": results,
            }
            encoded = json.dumps(record, ensure_ascii=False)
            with log_path.open("a", encoding="utf-8") as log:
                log.write(encoded + "\n")
            temp_state = state_path.with_suffix(state_path.suffix + ".tmp")
            temp_state.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(temp_state, state_path)
            print(encoded, flush=True)
            if consecutive_failed_cycles >= args.max_consecutive_failed_cycles:
                print(json.dumps({"status": "stopped", "reason": "consecutive_all_symbol_failures",
                                  "cycles": cycle}), flush=True)
                return 1
            if args.cycles and cycle >= args.cycles:
                break
            remaining = args.interval_seconds - (time.monotonic() - started)
            if remaining > 0:
                time.sleep(remaining)
    except KeyboardInterrupt:
        print(json.dumps({"status": "stopped", "cycles": cycle}), flush=True)
    finally:
        lock_handle.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
