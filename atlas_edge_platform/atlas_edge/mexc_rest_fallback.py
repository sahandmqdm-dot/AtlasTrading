from __future__ import annotations
import argparse
import asyncio
import json
import logging
import signal
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

from .adapters.global_perp import MexcPublicAdapter
from .domain import EventKind, MarketEvent, MarketType, utc_now
from .storage import EventStore

LOG = logging.getLogger("atlas_edge.mexc_rest_fallback")
SOURCE = "mexc.rest.fallback_orderbook.v1"


def build_snapshot_event(symbol: str, book: dict, received_at: str | None = None) -> MarketEvent:
    received = received_at or utc_now()
    exchange_ms = int(book["exchange_ts_ms"])
    observed = datetime.fromtimestamp(exchange_ms / 1000, tz=timezone.utc).isoformat(timespec="milliseconds")
    snapshot_id = f"mexc-rest:{book.get('sequence') or exchange_ms}:{exchange_ms}"
    payload = {
        "schema": "atlas.orderbook.snapshot.v1",
        "venue": "mexc",
        "symbol": symbol,
        "market_type": "PERPETUAL",
        "bids": book["bids"],
        "asks": book["asks"],
        "exchange_ts_ms": exchange_ms,
        "sequence": book.get("sequence"),
        "snapshot_id": snapshot_id,
        "sequence_valid": False,
        "snapshot_type": "REST_FALLBACK",
        "source": SOURCE,
    }
    return MarketEvent.create(
        venue="mexc", symbol=symbol, market_type=MarketType.PERPETUAL,
        kind=EventKind.ORDERBOOK, payload=payload, exchange_ts_ms=exchange_ms,
        source=SOURCE, sequence=book.get("sequence"), snapshot_id=snapshot_id,
        is_backfill=False, observed_at=observed,
        available_at=received, received_at=received,
    )


class MexcRestFallbackCollector:
    def __init__(self, catalog_path, database_path, interval_seconds=60, limit=20):
        self.catalog_path = Path(catalog_path)
        self.store = EventStore(database_path)
        self.adapter = MexcPublicAdapter()
        self.adapter.timeout = 8.0
        self.semaphore = asyncio.Semaphore(3)
        self.interval_seconds = max(30, int(interval_seconds))
        self.limit = max(5, min(100, int(limit)))
        self.stop = asyncio.Event()
        self.symbols = self._load_symbols()

    def _load_symbols(self):
        uri = self.catalog_path.resolve().as_uri() + "?mode=ro"
        db = sqlite3.connect(uri, uri=True, timeout=10)
        try:
            rows = db.execute(
                "SELECT symbol FROM instruments WHERE exchange='mexc' AND active=1 ORDER BY symbol"
            ).fetchall()
        finally:
            db.close()
        symbols = [str(row[0]) for row in rows]
        if not symbols or len(symbols) != len(set(symbols)):
            raise RuntimeError("mexc_fallback_catalog_invalid")
        return symbols

    async def fetch_one(self, symbol):
        async with self.semaphore:
            try:
                raw = None
                for attempt in range(2):
                    try:
                        raw = await asyncio.to_thread(self.adapter.fetch_orderbook, symbol, self.limit)
                        break
                    except Exception as exc:
                        transient = "timed out" in str(exc).lower() or isinstance(exc, TimeoutError)
                        if not transient or attempt == 1:
                            raise
                        await asyncio.sleep(0.35)
                book = self.adapter.normalize_orderbook(symbol, raw)
                event = build_snapshot_event(symbol, book)
                result = (await asyncio.to_thread(self.store.append_many, [event], 15000))[0]
                if result["accepted"] or result["duplicate"]:
                    return {"symbol": symbol, "accepted": bool(result["accepted"]), "duplicate": bool(result["duplicate"])}
                LOG.warning("mexc_rest_fallback_rejected symbol=%s reasons=%s", symbol, result.get("reasons"))
                return {"symbol": symbol, "error": "quality_rejected"}
            except Exception as exc:
                LOG.warning("mexc_rest_fallback_failed symbol=%s error=%s", symbol, str(exc)[:240])
                return {"symbol": symbol, "error": f"{type(exc).__name__}:{str(exc)[:180]}"}

    async def run_cycle(self):
        started = time.monotonic()
        tasks = []
        for symbol in self.symbols:
            if self.stop.is_set():
                break
            tasks.append(asyncio.create_task(self.fetch_one(symbol)))
            await asyncio.sleep(0.15)
        results = await asyncio.gather(*tasks)
        report = {
            "at": utc_now(), "symbols_expected": len(self.symbols),
            "accepted": sum(1 for x in results if x.get("accepted")),
            "duplicates": sum(1 for x in results if x.get("duplicate")),
            "errors": sum(1 for x in results if x.get("error")),
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "database_integrity": await asyncio.to_thread(self.store.integrity_check),
        }
        LOG.info("MEXC_REST_FALLBACK_CYCLE %s", json.dumps(report, sort_keys=True))
        return report

    async def run(self, once=False):
        while not self.stop.is_set():
            started = time.monotonic()
            await self.run_cycle()
            if once:
                break
            delay = max(1.0, self.interval_seconds - (time.monotonic() - started))
            try:
                await asyncio.wait_for(self.stop.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass


def main():
    parser = argparse.ArgumentParser(description="Read-only MEXC REST orderbook snapshot fallback")
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--database", required=True)
    parser.add_argument("--interval-seconds", type=int, default=60)
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    collector = MexcRestFallbackCollector(args.catalog, args.database, args.interval_seconds, args.limit)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, collector.stop.set)
        except (NotImplementedError, RuntimeError):
            pass
    try:
        loop.run_until_complete(collector.run(args.once))
    finally:
        loop.close()


if __name__ == "__main__":
    main()