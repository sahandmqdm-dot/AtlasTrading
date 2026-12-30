from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import sqlite3
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .transfer import TransferManager

LOG = logging.getLogger("atlas_edge.transfer_worker")
DEFAULT_RECEIVER = "http://100.75.247.95:8790/v2/events"


@dataclass
class TransferWorkerStats:
    batches_imported: int = 0
    events_imported: int = 0
    bytes_imported: int = 0
    retries: int = 0
    errors: int = 0
    last_batch_id: str | None = None
    last_acknowledged_at: str | None = None
    last_error: str | None = None


class TransferWorker:
    """Bounded VPS-to-Windows transfer loop with exact-ACK source cleanup."""

    def __init__(
        self, *, source_db, spool_dir, stop, receiver_url=DEFAULT_RECEIVER,
        min_batch_events=1000, max_batch_events=5000, max_wait_seconds=15.0,
        poll_interval_seconds=2.0, retry_max_seconds=30.0, manager=None,
    ):
        if min_batch_events < 1 or max_batch_events < min_batch_events:
            raise ValueError("invalid_transfer_batch_limits")
        if max_wait_seconds < 0 or poll_interval_seconds <= 0 or retry_max_seconds <= 0:
            raise ValueError("invalid_transfer_timing")
        self.source_db = Path(source_db)
        self.spool_dir = Path(spool_dir)
        self.stop = stop
        self.receiver_url = receiver_url
        self.min_batch_events = int(min_batch_events)
        self.max_batch_events = int(max_batch_events)
        self.max_wait_seconds = float(max_wait_seconds)
        self.poll_interval_seconds = float(poll_interval_seconds)
        self.retry_max_seconds = float(retry_max_seconds)
        self.manager = manager or TransferManager(self.source_db, self.spool_dir)
        self.stats = TransferWorkerStats()
        self._first_pending_monotonic = None

    def pending_event_count(self):
        if not self.source_db.exists():
            return 0
        uri = self.source_db.resolve().as_uri() + "?mode=ro"
        db = sqlite3.connect(uri, uri=True, timeout=10)
        try:
            tables = {row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )}
            if "market_events" not in tables:
                return 0
            return int(db.execute("SELECT COUNT(*) FROM market_events").fetchone()[0])
        finally:
            db.close()

    def pending_batch_ids(self):
        return sorted(
            path.name[:-len(".manifest.json")]
            for path in self.spool_dir.glob("*.manifest.json")
        )

    @staticmethod
    def new_batch_id():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        return f"events-{stamp}-{uuid.uuid4().hex[:8]}"

    async def run_once(self):
        pending = await asyncio.to_thread(self.pending_batch_ids)
        if len(pending) > 1:
            raise RuntimeError("multiple_pending_batches_fail_closed")

        if pending:
            batch_id = pending[0]
            manifest_path = self.spool_dir / (batch_id + ".manifest.json")
            meta = json.loads(await asyncio.to_thread(
                manifest_path.read_text, encoding="utf-8"
            ))
        else:
            count = await asyncio.to_thread(self.pending_event_count)
            if count == 0:
                self._first_pending_monotonic = None
                return None
            now = time.monotonic()
            if self._first_pending_monotonic is None:
                self._first_pending_monotonic = now
            if count < self.min_batch_events and now - self._first_pending_monotonic < self.max_wait_seconds:
                return None
            batch_id = self.new_batch_id()
            meta = await asyncio.to_thread(
                self.manager.create_batch, batch_id, min(count, self.max_batch_events)
            )

        # TransferManager allow-lists only the exact operational v2 events endpoint.
        # It validates the complete ACK/read-back hash before purging exact event IDs.
        result = await asyncio.to_thread(
            self.manager.upload_batch, batch_id, self.receiver_url
        )
        self.stats.batches_imported += 1
        self.stats.events_imported += int(meta.get("event_count", 0))
        self.stats.bytes_imported += int(meta.get("byte_count", 0))
        self.stats.last_batch_id = batch_id
        self.stats.last_acknowledged_at = datetime.now(timezone.utc).isoformat()
        self.stats.last_error = None
        self._first_pending_monotonic = None
        LOG.info("transfer_imported batch_id=%s events=%s bytes=%s",
                 batch_id, meta.get("event_count"), meta.get("byte_count"))
        return result

    async def run(self):
        backoff = self.poll_interval_seconds
        while not self.stop.is_set():
            try:
                await self.run_once()
                backoff = self.poll_interval_seconds
                self.stats.last_error = None
            except Exception as exc:
                self.stats.errors += 1
                self.stats.retries += 1
                self.stats.last_error = f"{type(exc).__name__}: {exc}"[:500]
                LOG.warning("transfer_retry error=%s backoff_seconds=%.1f",
                            self.stats.last_error, backoff)
                try:
                    await asyncio.wait_for(self.stop.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(self.retry_max_seconds, max(self.poll_interval_seconds, backoff * 2))
                continue
            try:
                await asyncio.wait_for(self.stop.wait(), timeout=self.poll_interval_seconds)
            except asyncio.TimeoutError:
                pass
        return self.stats


def main():
    parser = argparse.ArgumentParser(description="Atlas exact-ACK VPS-to-Windows event transfer")
    parser.add_argument("--database", required=True)
    parser.add_argument("--spool", required=True)
    parser.add_argument("--receiver", default=DEFAULT_RECEIVER)
    parser.add_argument("--min-batch-events", type=int, default=1000)
    parser.add_argument("--max-batch-events", type=int, default=5000)
    parser.add_argument("--max-wait-seconds", type=float, default=15)
    parser.add_argument("--poll-interval-seconds", type=float, default=2)
    parser.add_argument("--retry-max-seconds", type=float, default=30)
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    stop = asyncio.Event()
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    def request_stop(*_):
        loop.call_soon_threadsafe(stop.set)
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, request_stop)
        except (ValueError, OSError):
            pass
    worker = TransferWorker(
        source_db=args.database, spool_dir=args.spool, stop=stop,
        receiver_url=args.receiver, min_batch_events=args.min_batch_events,
        max_batch_events=args.max_batch_events, max_wait_seconds=args.max_wait_seconds,
        poll_interval_seconds=args.poll_interval_seconds,
        retry_max_seconds=args.retry_max_seconds,
    )
    try:
        stats = loop.run_until_complete(worker.run())
        print(json.dumps(stats.__dict__, indent=2, ensure_ascii=False), flush=True)
    finally:
        loop.close()


if __name__ == "__main__":
    main()
