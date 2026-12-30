"""Run resumable OHLCV historical backfill or independent live collection."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from atlas.market_data.bybit import BybitMarketDataProvider
from atlas.market_data.okx import OKXMarketDataProvider
from atlas.research.collection_service import OHLCVCollectionService


def _dt(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError(
            "timestamp must include timezone, e.g. 2026-01-01T00:00:00Z"
        )
    return parsed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("backfill", "live"), required=True)
    parser.add_argument(
        "--symbol", action="append", required=True, help="repeat for multiple symbols"
    )
    parser.add_argument(
        "--timeframe", action="append", required=True, help="repeat for multiple timeframes"
    )
    parser.add_argument("--start", type=_dt)
    parser.add_argument("--end", type=_dt)
    parser.add_argument("--dataset-db", type=Path, default=None)
    parser.add_argument("--state-db", type=Path, default=Path("runtime/collector_state.sqlite3"))
    parser.add_argument("--provider", choices=("okx", "bybit"), default="okx")
    parser.add_argument("--interval-seconds", type=int, default=30)
    parser.add_argument("--page-limit", type=int, default=1000)
    parser.add_argument("--max-pages", type=int, default=5)
    args = parser.parse_args()
    provider = (
        OKXMarketDataProvider(timeout_seconds=8)
        if args.provider == "okx"
        else BybitMarketDataProvider(market_type="linear", timeout_seconds=8)
    )
    service = OHLCVCollectionService(args.dataset_db, args.state_db, provider=provider)
    if args.mode == "backfill":
        if args.start is None or args.end is None:
            parser.error("--start and --end are required in backfill mode")
        for symbol in args.symbol:
            for timeframe in args.timeframe:
                print(
                    service.historical_backfill(
                        symbol,
                        timeframe,
                        start_at=args.start,
                        end_at=args.end,
                        page_limit=args.page_limit,
                        max_pages=args.max_pages,
                    ),
                    flush=True,
                )
        return 0
    try:
        service.run_live(
            args.symbol,
            args.timeframe,
            interval_seconds=args.interval_seconds,
            limit=args.page_limit,
        )
    except KeyboardInterrupt:
        service.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
