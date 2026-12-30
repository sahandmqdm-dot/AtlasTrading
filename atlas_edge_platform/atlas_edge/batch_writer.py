"""Async bounded batch writer for public market-data events."""
from __future__ import annotations
import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from .domain import EventKind, MarketEvent

@dataclass
class BatchWriterStats:
    received: int = 0
    accepted: int = 0
    rejected: int = 0
    duplicates: int = 0
    batches: int = 0
    errors: int = 0
    queue_high_watermark: int = 0

class AsyncBatchEventSink:
    def __init__(self, store, *, batch_size=128, flush_interval=0.05,
                 queue_size=8192, max_age_ms=5000):
        if batch_size < 1 or queue_size < batch_size or flush_interval <= 0:
            raise ValueError("invalid_batch_writer_limits")
        self.store=store
        self.batch_size=int(batch_size)
        self.flush_interval=float(flush_interval)
        self.max_age_ms=int(max_age_ms)
        self.queue=asyncio.Queue(maxsize=int(queue_size))
        self.stats=BatchWriterStats()
        self._task=None
        self._closing=False

    async def start(self):
        if self._task is not None:
            raise RuntimeError("batch_writer_already_started")
        self._closing=False
        self._task=asyncio.create_task(self._writer_loop())
        return self

    def _event_from_book(self, book):
        if not isinstance(book, dict):
            raise ValueError("orderbook_payload_must_be_object")
        if book.get("market_type") != "PERPETUAL":
            raise ValueError("market_type_invariant_failed")
        if book.get("sequence_valid") is not True:
            raise ValueError("sequence_invariant_failed")
        if not book.get("sequence") or not book.get("exchange_ts_ms"):
            raise ValueError("event_lineage_incomplete")
        available_at = None
        available_at_ms = book.get("available_at_ms")
        if available_at_ms is not None:
            available_at = datetime.fromtimestamp(
                int(available_at_ms) / 1000, tz=timezone.utc
            ).isoformat(timespec="milliseconds")
        source_depth = min(len(book["bids"]), len(book["asks"]))
        persist_depth = int(book.get("persist_depth", source_depth))
        if persist_depth < 1 or persist_depth > 1000:
            raise ValueError("persist_depth_out_of_range")
        bids = book["bids"][:persist_depth]
        asks = book["asks"][:persist_depth]
        return MarketEvent.create(
            venue=book["venue"], symbol=book["symbol"],
            market_type=book["market_type"], kind=EventKind.ORDERBOOK,
            payload={
                "bids": bids, "asks": asks,
                "source": book["source"], "sequence_valid": True,
                "snapshot_policy": (
                    "coalesced_full_book" if int(book.get("sampling_interval_ms", 0)) > 0
                    else "event_driven"
                ),
                "sampling_interval_ms": int(book.get("sampling_interval_ms", 0)),
                "persisted_depth_levels": min(len(bids), len(asks)),
                "source_depth_levels": source_depth,
            },
            exchange_ts_ms=int(book["exchange_ts_ms"]),
            source=book["source"], sequence=str(book["sequence"]),
            snapshot_id=book.get("snapshot_id"), available_at=available_at,
        )

    async def enqueue_book(self, book):
        """Queue a normalized book and return its Future without waiting for SQLite."""
        return await self.enqueue_event(self._event_from_book(book))

    async def __call__(self, book):
        future = await self.enqueue_book(book)
        return await future

    async def enqueue_event(self, event):
        if self._task is None or self._closing:
            raise RuntimeError("batch_writer_not_running")
        if not isinstance(event, MarketEvent):
            raise TypeError("ingest_event_requires_MarketEvent")
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        self.stats.received += 1
        await self.queue.put((event, future))
        self.stats.queue_high_watermark = max(
            self.stats.queue_high_watermark, self.queue.qsize()
        )
        return future

    async def ingest_event(self, event):
        future = await self.enqueue_event(event)
        return await future

    async def _writer_loop(self):
        while True:
            if self._closing and self.queue.empty():
                break
            try:
                first=await asyncio.wait_for(self.queue.get(),timeout=self.flush_interval)
            except asyncio.TimeoutError:
                continue
            batch=[first]
            while len(batch)<self.batch_size:
                try: batch.append(self.queue.get_nowait())
                except asyncio.QueueEmpty: break
            try:
                results=await asyncio.to_thread(
                    self.store.append_many,[item[0] for item in batch],self.max_age_ms
                )
                self.stats.batches+=1
                for (_,future),result in zip(batch,results):
                    if result["accepted"]: self.stats.accepted+=1
                    elif result["duplicate"]: self.stats.duplicates+=1
                    else: self.stats.rejected+=1
                    if not future.done(): future.set_result(result)
            except Exception as exc:
                self.stats.errors+=len(batch)
                for _,future in batch:
                    if not future.done(): future.set_exception(exc)
            finally:
                for _ in batch: self.queue.task_done()

    async def close(self):
        if self._task is None:
            return
        self._closing=True
        await self.queue.join()
        await self._task
        self._task=None

    async def __aenter__(self):
        return await self.start()

    async def __aexit__(self,exc_type,exc,tb):
        await self.close()