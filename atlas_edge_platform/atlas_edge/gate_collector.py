"""Gate public order-book to Edge event-store bridge (read-only, single-symbol pilot)."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path

from .adapters.gate import GatePublicAdapter
from .adapters.gate_ws import GateOrderbookSession
from .domain import EventKind, MarketEvent
from .service import IngestionService
from .storage import EventStore
from .gate_multi_ws import GateMultiSymbolSession


@dataclass
class GateIngestionStats:
    received: int = 0
    accepted: int = 0
    rejected: int = 0
    duplicates: int = 0
    reasons: dict[str, int] = field(default_factory=dict)


class GateBookEventSink:
    """Converts sequence-validated Gate books to canonical Edge events."""

    def __init__(self, store: EventStore, max_age_ms: int = 5000):
        self.store = store
        self.ingestion = IngestionService(store, max_age_ms=max_age_ms)
        self.stats = GateIngestionStats()

    async def __call__(self, book: dict):
        self.stats.received += 1
        if book.get("market_type") != "PERPETUAL":
            raise ValueError("gate_market_type_invariant_failed")
        if book.get("sequence_valid") is not True:
            raise ValueError("gate_sequence_invariant_failed")
        if not book.get("sequence") or not book.get("exchange_ts_ms"):
            raise ValueError("gate_event_lineage_incomplete")

        event = MarketEvent.create(
            venue="gate",
            symbol=book["symbol"],
            market_type="PERPETUAL",
            kind=EventKind.ORDERBOOK,
            payload={
                "bids": book["bids"],
                "asks": book["asks"],
                "source": book["source"],
                "sequence_valid": True,
            },
            exchange_ts_ms=int(book["exchange_ts_ms"]),
            source=book["source"],
            sequence=str(book["sequence"]),
            snapshot_id=book.get("snapshot_id"),
        )
        result = self.ingestion.ingest(event)
        if result["accepted"]:
            self.stats.accepted += 1
        elif result.get("duplicate"):
            self.stats.duplicates += 1
        else:
            self.stats.rejected += 1
            for reason in result.get("reasons", ()):
                self.stats.reasons[reason] = self.stats.reasons.get(reason, 0) + 1
        return result


async def run_gate_symbol(
    symbol: str,
    database: str | Path,
    stop: asyncio.Event,
    depth: int = 20,
    frequency: str = "100ms",
    max_age_ms: int = 5000,
):
    """Pilot runner. It does not create system services or enable trading."""
    store = EventStore(database)
    if store.integrity_check() != "ok":
        raise RuntimeError("edge_storage_integrity_failed")
    sink = GateBookEventSink(store, max_age_ms=max_age_ms)
    session = GateOrderbookSession(
        symbol=symbol,
        on_book=sink,
        adapter=GatePublicAdapter(),
        depth=depth,
        frequency=frequency,
    )
    await session.run_forever(stop)
    return {
        "symbol": symbol,
        "stats": vars(sink.stats),
        "sequence_gaps": session.gap_count,
        "websocket_messages": session.message_count,
        "database_integrity": store.integrity_check(),
        "trading_enabled": False,
    }


async def run_gate_multi_symbols(
    symbols: list[str],
    database: str | Path,
    stop: asyncio.Event,
    depth: int = 20,
    frequency: str = "100ms",
    max_age_ms: int = 5000,
    max_symbols_per_connection: int = 40,
):
    """Run public multi-symbol Gate collection into the local EventStore.

    The caller owns lifecycle and shutdown. No service is installed and
    this runner has no authenticated or order-placement capability.
    """
    store = EventStore(database)
    if store.integrity_check() != "ok":
        raise RuntimeError("edge_storage_integrity_failed")
    sink = GateBookEventSink(store, max_age_ms=max_age_ms)
    session = GateMultiSymbolSession(
        symbols=symbols,
        on_book=sink,
        depth=depth,
        frequency=frequency,
        max_symbols_per_connection=max_symbols_per_connection,
    )
    await session.run_forever(stop)
    return {
        "symbols": list(session.symbols),
        "stats": vars(sink.stats),
        "sequence_gaps": session.gap_count,
        "resnapshots": session.resnapshot_count,
        "websocket_messages": session.message_count,
        "database_integrity": store.integrity_check(),
        "trading_enabled": False,
    }


async def run_gate_sharded_symbols(
    symbols: list[str],
    database: str | Path,
    stop: asyncio.Event,
    shard_size: int = 10,
    startup_stagger_seconds: float = 1.5,
    depth: int = 20,
    frequency: str = "100ms",
    max_age_ms: int = 5000,
    max_shards: int = 120,
):
    """Run public Gate order-book collection over staggered, small WS shards.

    This function does not install a service or enable trading. A caller owns
    the stop event and lifecycle. Shards share one WAL EventStore.
    """
    if not symbols:
        raise ValueError("gate_symbols_required")
    if shard_size < 1 or shard_size > 10:
        raise ValueError("gate_shard_size_must_be_1_to_10")
    if startup_stagger_seconds < 0:
        raise ValueError("invalid_gate_startup_stagger")
    normalized = [GatePublicAdapter._symbol(symbol) for symbol in symbols]
    if len(set(normalized)) != len(normalized):
        raise ValueError("duplicate_gate_symbols")
    shards = [normalized[i:i + shard_size] for i in range(0, len(normalized), shard_size)]
    if len(shards) > max_shards:
        raise ValueError("gate_shard_connection_safety_limit_exceeded")

    store = EventStore(database)
    if store.integrity_check() != "ok":
        raise RuntimeError("edge_storage_integrity_failed")

    async def run_shard(index: int, shard: list[str]):
        if index and startup_stagger_seconds:
            try:
                await asyncio.wait_for(
                    stop.wait(),
                    timeout=index * startup_stagger_seconds,
                )
                return {
                    "symbols": list(shard),
                    "stats": vars(GateIngestionStats()),
                    "sequence_gaps": 0,
                    "resnapshots": 0,
                    "websocket_messages": 0,
                }
            except asyncio.TimeoutError:
                pass
        if stop.is_set():
            return {
                "symbols": list(shard),
                "stats": vars(GateIngestionStats()),
                "sequence_gaps": 0,
                "resnapshots": 0,
                "websocket_messages": 0,
            }
        sink = GateBookEventSink(store, max_age_ms=max_age_ms)
        session = GateMultiSymbolSession(
            symbols=shard,
            on_book=sink,
            depth=depth,
            frequency=frequency,
            max_symbols_per_connection=shard_size,
        )
        if stop.is_set():
            return {
                "symbols": list(shard),
                "stats": vars(sink.stats),
                "sequence_gaps": 0,
                "resnapshots": 0,
                "websocket_messages": 0,
            }
        collector_task = asyncio.create_task(session.run_forever(stop))
        stop_task = asyncio.create_task(stop.wait())
        try:
            done, _ = await asyncio.wait(
                {collector_task, stop_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if stop_task in done and not collector_task.done():
                collector_task.cancel()
            await asyncio.gather(collector_task, return_exceptions=True)
        finally:
            stop_task.cancel()
            await asyncio.gather(stop_task, return_exceptions=True)
        return {
            "symbols": list(shard),
            "stats": vars(sink.stats),
            "sequence_gaps": session.gap_count,
            "resnapshots": session.resnapshot_count,
            "websocket_messages": session.message_count,
        }

    tasks = [asyncio.create_task(run_shard(i, shard)) for i, shard in enumerate(shards)]
    try:
        shard_results = await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    return {
        "shard_count": len(shards),
        "symbols_requested": len(normalized),
        "shards": shard_results,
        "database_integrity": store.integrity_check(),
        "trading_enabled": False,
    }