"""Collect separate USD/IRR and USDT/IRR reference observations."""
from __future__ import annotations

import argparse
import sys
import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas.market_data.fx_collector import collect_once


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="collect one snapshot and exit")
    parser.add_argument("--interval-seconds", type=int, default=60)
    parser.add_argument("--db", type=Path, default=None, help="SQLite history path")
    args = parser.parse_args()
    if args.interval_seconds < 15:
        parser.error("--interval-seconds must be at least 15")

    while True:
        try:
            result = collect_once(args.db)
            print(json.dumps(result, ensure_ascii=False, sort_keys=True), flush=True)
        except Exception as exc:
            print(json.dumps({
                "status": "collector_error",
                "error_type": type(exc).__name__,
            }), flush=True)
        if args.once:
            return 0
        try:
            time.sleep(args.interval_seconds)
        except KeyboardInterrupt:
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
