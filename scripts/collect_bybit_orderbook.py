"""Run the read-only Bybit linear order-book collector."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from atlas.market_data.order_book_journal import OrderBookJournal
from atlas.research.public_websocket_collection import BybitOrderBookWebSocketCollector


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Collect and reconstruct Bybit public linear order-book data."
    )
    parser.add_argument("--symbol", default="BTCUSDT")
    parser.add_argument("--depth", type=int, choices=(1, 50, 200, 1000), default=50)
    parser.add_argument(
        "--duration-seconds", type=float, default=0.0, help="0 means run until Ctrl+C."
    )
    parser.add_argument("--max-reconnects", type=int, default=None)
    parser.add_argument(
        "--db",
        type=Path,
        default=Path(os.getenv("ATLAS_ORDER_BOOK_DB", "runtime/order_book.sqlite3")),
    )
    return parser.parse_args()


async def run(args: argparse.Namespace) -> int:
    if args.duration_seconds < 0:
        raise ValueError("duration-seconds cannot be negative")
    if args.max_reconnects is not None and args.max_reconnects < 0:
        raise ValueError("max-reconnects cannot be negative")
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except (NotImplementedError, RuntimeError):
            signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop_event.set))
    if args.duration_seconds > 0:
        loop.call_later(args.duration_seconds, stop_event.set)

    collector = BybitOrderBookWebSocketCollector(
        journal=OrderBookJournal(args.db),
        depth=args.depth,
    )
    result = await collector.run(
        args.symbol,
        stop_event=stop_event,
        max_reconnects=args.max_reconnects,
        on_status=lambda state: print(json.dumps(state, ensure_ascii=False), flush=True),
    )
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0 if result["state"] == "STOPPED" else 1


def main() -> None:
    args = parse_args()
    raise SystemExit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
