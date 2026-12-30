from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import sqlite3
import time
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .adapters.gate import GatePublicAdapter
from .batch_writer import AsyncBatchEventSink
from .bybit import BybitPublicWsSession
from .domain import utc_now
from .gate_multi_ws import GateMultiSymbolSession
from .global_perp_ws import (
    BitgetPublicWsSession,
    KucoinFuturesPublicWsSession,
    MexcPublicWsSession,
)
from .storage import EventStore

LOG = logging.getLogger("atlas_edge.collector")
VENUES = ("gate", "bitget", "bybit", "mexc", "kucoin")
SHARD_SIZE = {"gate": 10, "bitget": 40, "mexc": 7, "kucoin": 80, "bybit": 50}
ASSET_PRIORITY = {
    "BTC": 0, "XBT": 0, "ETH": 1, "SOL": 2, "XRP": 3, "DOGE": 4,
    "BNB": 5, "ADA": 6, "LINK": 7, "AVAX": 8, "DOT": 9, "TRX": 10,
}


class CatalogError(RuntimeError):
    pass


def shard_symbols(symbols: list[str], size: int) -> list[list[str]]:
    if size < 1:
        raise ValueError("shard_size_must_be_positive")
    if len(symbols) != len(set(symbols)):
        raise ValueError("duplicate_symbols_in_shard_input")
    return [symbols[i:i + size] for i in range(0, len(symbols), size)]


def load_symbol_catalog(path: str | Path, limit_per_venue: int = 0) -> dict[str, list[str]]:
    """Read a previously verified inventory DB; never modifies the catalog source."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(path)
    uri = path.resolve().as_uri() + "?mode=ro"
    db = sqlite3.connect(uri, uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    try:
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise CatalogError("catalog_integrity_failed")
        tables = {r[0] for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        if not {"instruments", "fetch_runs"}.issubset(tables):
            raise CatalogError("catalog_schema_missing")
        columns = {r[1] for r in db.execute("PRAGMA table_info(instruments)")}
        required = {"exchange", "symbol", "base", "quote", "settle",
                    "contract_type", "status", "active"}
        if required - columns:
            raise CatalogError("catalog_columns_missing")
        successful = {
            r["exchange"]: int(r["instrument_count"])
            for r in db.execute("""
                SELECT exchange,instrument_count FROM fetch_runs
                WHERE ok=1 ORDER BY COALESCE(finished_at,started_at),run_id
            """)
        }
        output: dict[str, list[str]] = {}
        for venue in VENUES:
            if venue not in successful:
                raise CatalogError(f"catalog_successful_run_missing:{venue}")
            rows = db.execute("""
                SELECT symbol,base,quote,settle,contract_type,status
                FROM instruments WHERE exchange=? AND active=1
            """, (venue,)).fetchall()
            if not rows or len(rows) != successful[venue]:
                raise CatalogError(
                    f"catalog_count_mismatch:{venue}:run={successful[venue]}:rows={len(rows)}"
                )
            symbols = []
            for row in rows:
                if str(row["quote"]).upper() != "USDT" or str(row["settle"]).upper() != "USDT":
                    raise CatalogError(f"non_usdt_contract_in_catalog:{venue}:{row['symbol']}")
                if "PERPETUAL" not in str(row["contract_type"]).upper():
                    raise CatalogError(f"non_perpetual_in_catalog:{venue}:{row['symbol']}")
                status = str(row["status"]).strip().lower()
                if status not in {"trading", "open", "active", "normal", "0", "live"}:
                    raise CatalogError(f"inactive_contract_in_catalog:{venue}:{row['symbol']}")
                symbols.append((str(row["symbol"]), str(row["base"] or "")))
            if len({symbol for symbol, _ in symbols}) != len(symbols):
                raise CatalogError(f"duplicate_symbols_in_catalog:{venue}")
            symbols.sort(key=lambda item: (
                ASSET_PRIORITY.get(item[1].upper(), 100),
                item[0].upper(),
            ))
            chosen = symbols if limit_per_venue == 0 else symbols[:limit_per_venue]
            output[venue] = [symbol for symbol, _ in chosen]
        return output
    finally:
        db.close()


class GlobalPerpCollector:
    def __init__(
        self,
        *,
        catalog_path: str | Path,
        database_path: str | Path,
        limit_per_venue: int = 10,
        duration_seconds: float = 45,
        max_age_ms: int = 5000,
        queue_size: int = 16384,
        batch_size: int = 128,
        rest_concurrency: int = 12,
        startup_stagger_seconds: float = 0.25,
        sample_interval_ms: int = 1000,
        persist_depth: int = 5,
    ):
        if limit_per_venue < 0:
            raise ValueError("limit_per_venue_must_not_be_negative")
        if duration_seconds < 0:
            raise ValueError("duration_must_not_be_negative")
        if max_age_ms < 100 or queue_size < batch_size or rest_concurrency < 1:
            raise ValueError("invalid_collector_limits")
        if startup_stagger_seconds < 0:
            raise ValueError("invalid_startup_stagger")
        if sample_interval_ms < 0 or persist_depth < 1 or persist_depth > 1000:
            raise ValueError("invalid_sampling_or_persist_depth")
        self.catalog_path = Path(catalog_path)
        self.database_path = Path(database_path)
        self.limit_per_venue = int(limit_per_venue)
        self.duration_seconds = float(duration_seconds)
        self.max_age_ms = int(max_age_ms)
        self.queue_size = int(queue_size)
        self.batch_size = int(batch_size)
        self.rest_concurrency = int(rest_concurrency)
        self.startup_stagger_seconds = float(startup_stagger_seconds)
        self.sample_interval_ms = int(sample_interval_ms)
        self.persist_depth = int(persist_depth)
        self._last_persisted_mono: dict[tuple[str, str], float] = {}
        self.sampling_metrics: dict[str, dict[str, int]] = defaultdict(
            lambda: {"seen": 0, "persisted": 0, "coalesced": 0}
        )
        self.stop = asyncio.Event()
        self.store = EventStore(self.database_path)
        self.writer = AsyncBatchEventSink(
            self.store,
            batch_size=self.batch_size,
            flush_interval=0.05,
            queue_size=self.queue_size,
            max_age_ms=self.max_age_ms,
        )
        self.rest_semaphore = asyncio.Semaphore(self.rest_concurrency)
        self.sessions: dict[str, list[Any]] = defaultdict(list)
        self.session_tasks: list[asyncio.Task] = []
        self.timestamp_metrics: dict[str, dict[str, Any]] = defaultdict(lambda: {
            "count": 0, "pending": 0, "errors": 0,
            "observed_age_at_arrival_min_ms": None,
            "observed_age_at_arrival_max_ms": None,
            "observed_age_at_arrival_sum_ms": 0.0,
            "available_age_at_arrival_min_ms": None,
            "available_age_at_arrival_max_ms": None,
            "available_age_at_arrival_sum_ms": 0.0,
            "available_age_after_write_min_ms": None,
            "available_age_after_write_max_ms": None,
            "available_age_after_write_sum_ms": 0.0,
            "write_elapsed_sum_ms": 0.0, "write_elapsed_max_ms": 0.0,
            "accepted": 0, "rejected": 0, "duplicates": 0,
            "available_age_after_write_buckets": {
                "le_5000ms": 0, "5001_7500ms": 0, "7501_10000ms": 0,
                "10001_30000ms": 0, "gt_30000ms": 0, "future_lt_minus_1000ms": 0,
            },
        })
        self.event_quality: dict[tuple[str, str], dict[str, Any]] = defaultdict(lambda: {
            "pending": 0, "accepted": 0, "rejected": 0, "duplicates": 0,
            "last_sequence": None, "last_event_ms": None,
            "last_available_at_ms": None, "last_received_ms": None,
            "last_error": None,
        })
        self.run_ids = {venue: uuid.uuid4().hex for venue in VENUES}
        self.started_at = utc_now()

    @staticmethod
    def _update_range(metric: dict[str, Any], prefix: str, value: float | None):
        if value is None:
            return
        for suffix, reducer in (("min_ms", min), ("max_ms", max)):
            key = f"{prefix}_{suffix}"
            current = metric[key]
            metric[key] = value if current is None else reducer(current, value)
        metric[f"{prefix}_sum_ms"] += value

    def _on_write_complete(
        self, book: dict, venue: str, symbol: str,
        observed_ms: int, available_ms: int, arrival_ms: float,
        started_ns: int, future: asyncio.Future,
    ):
        metric = self.timestamp_metrics[venue]
        quality = self.event_quality[(venue, symbol)]
        metric["pending"] = max(0, metric["pending"] - 1)
        quality["pending"] = max(0, quality["pending"] - 1)
        now_ms = time.time() * 1000
        elapsed_ms = (time.monotonic_ns() - started_ns) / 1_000_000
        metric["write_elapsed_sum_ms"] += elapsed_ms
        metric["write_elapsed_max_ms"] = max(metric["write_elapsed_max_ms"], elapsed_ms)
        available_age_after_write = now_ms - available_ms if available_ms else None
        self._update_range(metric, "available_age_after_write", available_age_after_write)
        buckets = metric["available_age_after_write_buckets"]
        if available_age_after_write is not None:
            if available_age_after_write < -1000:
                buckets["future_lt_minus_1000ms"] += 1
            elif available_age_after_write <= 5000:
                buckets["le_5000ms"] += 1
            elif available_age_after_write <= 7500:
                buckets["5001_7500ms"] += 1
            elif available_age_after_write <= 10000:
                buckets["7501_10000ms"] += 1
            elif available_age_after_write <= 30000:
                buckets["10001_30000ms"] += 1
            else:
                buckets["gt_30000ms"] += 1

        try:
            result = future.result()
        except Exception as exc:
            metric["errors"] += 1
            quality["last_error"] = f"WRITER_ERROR:{type(exc).__name__}:{exc}"[:500]
            return

        quality["last_sequence"] = str(book.get("sequence"))
        quality["last_received_ms"] = int(now_ms)
        if result.get("accepted"):
            metric["accepted"] += 1
            quality["accepted"] += 1
            quality["last_event_ms"] = observed_ms
            quality["last_available_at_ms"] = available_ms
            quality["last_error"] = None
        elif result.get("duplicate"):
            metric["duplicates"] += 1
            quality["duplicates"] += 1
            quality["last_event_ms"] = observed_ms
            quality["last_available_at_ms"] = available_ms
            quality["last_error"] = None
        else:
            metric["rejected"] += 1
            quality["rejected"] += 1
            reasons = result.get("reasons") or ("event_rejected",)
            quality["last_error"] = ",".join(map(str, reasons))[:500]

    async def _ingest_book(self, book: dict):
        venue = str(book.get("venue") or "unknown")
        symbol = str(book.get("symbol") or "unknown")
        observed_ms = int(book.get("exchange_ts_ms") or 0)
        available_ms = int(book.get("available_at_ms") or observed_ms)
        arrival_ms = time.time() * 1000
        observed_age = arrival_ms - observed_ms if observed_ms else None
        available_age = arrival_ms - available_ms if available_ms else None
        sampling = self.sampling_metrics[venue]
        sampling["seen"] += 1
        now_mono = time.monotonic()
        identity = (venue, symbol)
        last_persisted = self._last_persisted_mono.get(identity)
        if (
            self.sample_interval_ms > 0
            and last_persisted is not None
            and (now_mono - last_persisted) * 1000 < self.sample_interval_ms
        ):
            sampling["coalesced"] += 1
            return {"queued": True, "sampled": True}
        enriched = dict(book)
        enriched["persist_depth"] = self.persist_depth
        enriched["sampling_interval_ms"] = self.sample_interval_ms
        metric = self.timestamp_metrics[venue]
        quality = self.event_quality[(venue, symbol)]
        metric["count"] += 1
        metric["pending"] += 1
        quality["pending"] += 1
        self._update_range(metric, "observed_age_at_arrival", observed_age)
        self._update_range(metric, "available_age_at_arrival", available_age)
        started_ns = time.monotonic_ns()
        try:
            future = await self.writer.enqueue_book(enriched)
        except Exception:
            metric["pending"] = max(0, metric["pending"] - 1)
            quality["pending"] = max(0, quality["pending"] - 1)
            metric["errors"] += 1
            raise
        self._last_persisted_mono[identity] = now_mono
        sampling["persisted"] += 1
        future.add_done_callback(
            lambda completed: self._on_write_complete(
                enriched, venue, symbol, observed_ms, available_ms,
                arrival_ms, started_ns, completed,
            )
        )
        return {"queued": True}

    def _timestamp_report(self):
        report = {}
        for venue, metric in self.timestamp_metrics.items():
            count = int(metric["count"])
            item = dict(metric)
            for prefix in (
                "observed_age_at_arrival",
                "available_age_at_arrival",
                "available_age_after_write",
            ):
                item[f"{prefix}_avg_ms"] = (
                    round(metric[f"{prefix}_sum_ms"] / count, 2) if count else None
                )
                item.pop(f"{prefix}_sum_ms", None)
            item["write_elapsed_avg_ms"] = (
                round(metric["write_elapsed_sum_ms"] / count, 2) if count else None
            )
            item.pop("write_elapsed_sum_ms", None)
            report[venue] = item
        return report

    def _build_sessions(self, catalog: dict[str, list[str]]):
        specs = []
        for venue in VENUES:
            symbols = catalog[venue]
            shards = shard_symbols(symbols, SHARD_SIZE[venue])
            for shard_index, shard in enumerate(shards):
                if venue == "gate":
                    session = GateMultiSymbolSession(
                        symbols=shard,
                        on_book=self._ingest_book,
                        depth=20,
                        frequency="100ms",
                        max_symbols_per_connection=10,
                        rest_semaphore=self.rest_semaphore,
                    )
                elif venue == "bitget":
                    session = BitgetPublicWsSession(
                        shard, self._ingest_book, self.stop, depth_channel="books5",
                        rest_semaphore=self.rest_semaphore,
                    )
                elif venue == "mexc":
                    session = MexcPublicWsSession(
                        shard, self._ingest_book, self.stop, depth_limit=20,
                        rest_semaphore=self.rest_semaphore,
                    )
                elif venue == "kucoin":
                    session = KucoinFuturesPublicWsSession(
                        shard, self._ingest_book, self.stop, depth=20,
                        rest_semaphore=self.rest_semaphore,
                    )
                elif venue == "bybit":
                    session = BybitPublicWsSession(
                        shard, self._ingest_book, self.stop, depth=50,
                        rest_semaphore=self.rest_semaphore,
                    )
                else:
                    raise ValueError(f"unsupported_venue:{venue}")
                self.sessions[venue].append(session)
                specs.append((venue, shard_index, session))
        return specs

    async def _run_session(self, venue, shard_index, session, global_index):
        delay = global_index * self.startup_stagger_seconds
        if delay:
            try:
                await asyncio.wait_for(self.stop.wait(), timeout=delay)
                return
            except asyncio.TimeoutError:
                pass
        if self.stop.is_set():
            return

        if venue == "gate":
            runner = asyncio.create_task(session.run_forever(self.stop))
        else:
            runner = asyncio.create_task(session.run_forever())
        stopper = asyncio.create_task(self.stop.wait())
        try:
            done, _ = await asyncio.wait(
                {runner, stopper}, return_when=asyncio.FIRST_COMPLETED
            )
            if stopper in done and not runner.done():
                runner.cancel()
            result = await asyncio.gather(runner, return_exceptions=True)
            if result and isinstance(result[0], Exception) and not isinstance(result[0], asyncio.CancelledError):
                LOG.error("session_task_failed venue=%s shard=%s error=%r",
                          venue, shard_index, result[0])
        finally:
            stopper.cancel()
            if not runner.done():
                runner.cancel()
            await asyncio.gather(runner, stopper, return_exceptions=True)

    def _health_rows(self):
        now_ms = int(time.time() * 1000)
        # A sampled persistence policy intentionally emits less often than raw
        # WS updates. Do not mark a healthy symbol stale between scheduled
        # snapshots; the raw sequence state machine still processes every delta.
        freshness_limit_ms = max(self.max_age_ms * 2, self.sample_interval_ms * 2)
        rows = []
        for venue, sessions in self.sessions.items():
            for session in sessions:
                if venue == "gate":
                    symbols = session.states.items()
                else:
                    symbols = session.stats.symbols.items()
                for symbol, state_or_item in symbols:
                    quality = self.event_quality.get((venue, symbol), {})
                    available_ms = quality.get("last_available_at_ms")
                    age = None if available_ms is None else now_ms - int(available_ms)
                    if quality.get("pending", 0) > 0 and quality.get("accepted", 0) == 0:
                        status = "PERSISTING"
                    elif quality.get("last_error") and "STALE_EVENT" in quality["last_error"]:
                        status = "STALE"
                    elif quality.get("accepted", 0) > 0 and age is not None and 0 <= age <= freshness_limit_ms:
                        status = "ACTIVE"
                    elif quality.get("accepted", 0) > 0 and (age is None or age > self.max_age_ms * 2 or age < 0):
                        status = "STALE"
                    else:
                        status = getattr(state_or_item, "status", "SYNCING")
                    if venue == "gate":
                        gaps = session.symbol_gaps[symbol]
                        messages = session.symbol_messages[symbol]
                        attempts = 1 if state_or_item.valid else 0
                        last_sequence = quality.get("last_sequence") or str(state_or_item.last_update_id)
                    else:
                        gaps = state_or_item.gaps
                        messages = state_or_item.messages
                        attempts = state_or_item.attempts
                        last_sequence = quality.get("last_sequence") or state_or_item.last_sequence
                    rows.append({
                        "venue": venue, "symbol": symbol, "status": status,
                        "attempts": attempts, "messages": messages,
                        "accepted": quality.get("accepted", 0),
                        "rejected": quality.get("rejected", 0),
                        "gaps": gaps,
                        "resnapshots": (
                            session.symbol_resnapshots[symbol] if venue == "gate"
                            else state_or_item.resnapshots
                        ),
                        "last_sequence": last_sequence,
                        "last_event_ms": quality.get("last_event_ms"),
                        "last_error": quality.get("last_error") or (
                            None if venue == "gate" else state_or_item.last_error
                        ),
                    })
        return rows

    async def _health_loop(self):
        while not self.stop.is_set():
            await asyncio.to_thread(self.store.upsert_symbol_health, self._health_rows())
            try:
                await asyncio.wait_for(self.stop.wait(), timeout=10)
            except asyncio.TimeoutError:
                pass

    def _run_record_start(self):
        with self.store.connect() as db:
            for venue in VENUES:
                db.execute("""
                    INSERT INTO ingestion_runs(run_id,venue,started_at,status,accepted,rejected)
                    VALUES(?,?,?,'RUNNING',0,0)
                """, (self.run_ids[venue], venue, self.started_at))

    def _run_record_finish(self):
        finished = utc_now()
        with self.store.connect() as db:
            for venue, sessions in self.sessions.items():
                metric = self.timestamp_metrics[venue]
                accepted = metric["accepted"]
                rejected = metric["rejected"]
                gaps = (
                    sum(s.gap_count for s in sessions) if venue == "gate"
                    else sum(sum(x.gaps for x in s.stats.symbols.values()) for s in sessions)
                )
                errors = (
                    metric["errors"] +
                    (0 if venue == "gate" else sum(s.stats.errors for s in sessions))
                )
                status = "STOPPED" if self.stop.is_set() else "FAILED"
                error = json.dumps({"gaps": gaps, "session_errors": errors}, separators=(",", ":"))
                db.execute("""
                    UPDATE ingestion_runs SET finished_at=?,status=?,accepted=?,rejected=?,error=?
                    WHERE run_id=?
                """, (finished,status,accepted,rejected,error,self.run_ids[venue]))

    async def run(self):
        catalog = load_symbol_catalog(self.catalog_path, self.limit_per_venue)
        if self.store.schema_check() != "ok":
            raise RuntimeError("edge_storage_integrity_failed")
        specs = self._build_sessions(catalog)
        if not specs:
            raise RuntimeError("no_collector_sessions_created")
        self._run_record_start()
        await self.writer.start()
        health_task = asyncio.create_task(self._health_loop(), name="collector-health")
        for index, (venue, shard_index, session) in enumerate(specs):
            task = asyncio.create_task(
                self._run_session(venue, shard_index, session, index),
                name=f"{venue}-shard-{shard_index}",
            )
            self.session_tasks.append(task)

        timer_task = None
        try:
            if self.duration_seconds > 0:
                timer_task = asyncio.create_task(asyncio.sleep(self.duration_seconds))
                await timer_task
                self.stop.set()
            else:
                await self.stop.wait()
        finally:
            self.stop.set()
            await asyncio.gather(*self.session_tasks, return_exceptions=True)
            health_task.cancel()
            await asyncio.gather(health_task, return_exceptions=True)
            await asyncio.to_thread(self.store.upsert_symbol_health, self._health_rows())
            await self.writer.close()
            self._run_record_finish()

        report = {
            "status": "STOPPED",
            "started_at": self.started_at,
            "finished_at": utc_now(),
            "duration_seconds": self.duration_seconds,
            "catalog_path": str(self.catalog_path),
            "database_path": str(self.database_path),
            "symbols_requested": {venue: len(catalog[venue]) for venue in VENUES},
            "shards": {venue: len(self.sessions[venue]) for venue in VENUES},
            "writer": vars(self.writer.stats),
            "timestamp_age_metrics": self._timestamp_report(),
            "sampling_metrics": dict(self.sampling_metrics),
            "sampling_policy": {
                "sample_interval_ms": self.sample_interval_ms,
                "persist_depth_levels": self.persist_depth,
                "raw_deltas_processed_for_sequence": True,
                "coalesced_samples_are_not_backfill": True,
            },
            "queue_high_watermark": self.writer.stats.queue_high_watermark,
            "queue_remaining": self.writer.queue.qsize(),
            "database_integrity": "NOT_CHECKED_ON_LIVE_INGEST",
            "schema_status": self.store.schema_check(),
            "trading_enabled": False,
            "private_account_api": False,
        }
        print(json.dumps(report, indent=2, ensure_ascii=False, default=str), flush=True)
        if report["schema_status"] != "ok" or report["queue_remaining"] != 0:
            raise RuntimeError("collector_shutdown_schema_or_flush_failed")
        return report


def main():
    parser = argparse.ArgumentParser(description="Atlas read-only public USDT perpetual collector")
    parser.add_argument("--catalog", required=True, help="Qualified read-only instruments SQLite")
    parser.add_argument("--database", required=True, help="Dedicated Edge event database")
    parser.add_argument("--limit-per-venue", type=int, default=10,
                        help="Pilot symbol cap per exchange; 0 requires --allow-full-catalog")
    parser.add_argument("--allow-full-catalog", action="store_true",
                        help="Explicitly permit all symbols in the qualified catalog")
    parser.add_argument("--duration-seconds", type=float, default=45)
    parser.add_argument("--max-age-ms", type=int, default=5000)
    parser.add_argument("--queue-size", type=int, default=16384)
    parser.add_argument("--batch-size", type=int, default=128)
    parser.add_argument("--rest-concurrency", type=int, default=12)
    parser.add_argument("--startup-stagger-seconds", type=float, default=0.25)
    parser.add_argument("--sample-interval-ms", type=int, default=1000,
                        help="Persist at most one full-book snapshot per symbol per interval; 0 persists every update")
    parser.add_argument("--persist-depth", type=int, default=5,
                        help="Persisted levels per side; state machines still process their configured full depth")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()
    if args.limit_per_venue == 0 and not args.allow_full_catalog:
        parser.error("--limit-per-venue 0 requires --allow-full-catalog")
    if args.limit_per_venue > 0 and args.allow_full_catalog:
        parser.error("--allow-full-catalog is only valid with --limit-per-venue 0")
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    collector = GlobalPerpCollector(
        catalog_path=args.catalog,
        database_path=args.database,
        limit_per_venue=args.limit_per_venue,
        duration_seconds=args.duration_seconds,
        max_age_ms=args.max_age_ms,
        queue_size=args.queue_size,
        batch_size=args.batch_size,
        rest_concurrency=args.rest_concurrency,
        startup_stagger_seconds=args.startup_stagger_seconds,
        sample_interval_ms=args.sample_interval_ms,
        persist_depth=args.persist_depth,
    )
    async def serve():
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, collector.stop.set)
            except (NotImplementedError, RuntimeError):
                pass
        await collector.run()

    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        collector.stop.set()
        raise


if __name__ == "__main__":
    main()
