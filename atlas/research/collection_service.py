"""Independent resumable historical backfill and continuous live OHLCV collection.

Historical completion never stops the live loop. All writes are append-only and
idempotent; source conflicts are surfaced instead of silently overwritten.
"""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import replace
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from atlas.market_data.database import AtlasMarketDataDatabase, DEFAULT_MARKET_DATA_DB
from atlas.market_data.okx import OKXMarketDataProvider
from atlas.market_data.temporal_integrity import audit_ohlcv_batch
from atlas.research.ohlcv_store import OHLCVDatasetStore
from atlas.trading.backtest import _timeframe_seconds


def _utc_ms(value: datetime) -> int:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("start/end must be timezone-aware datetimes")
    return int(value.astimezone(UTC).timestamp() * 1000)


class OHLCVCollectionService:
    """Stateful collector with independently callable backfill and live cycles."""

    def __init__(
        self,
        dataset_db: str | Path | None = None,
        state_db: str | Path = "runtime/collector_state.sqlite3",
        *,
        provider: Any | None = None,
        clock: Any = time.time,
    ) -> None:
        canonical_db = Path(dataset_db) if dataset_db is not None else DEFAULT_MARKET_DATA_DB
        if canonical_db.resolve() == DEFAULT_MARKET_DATA_DB.resolve():
            AtlasMarketDataDatabase(canonical_db)
        self.dataset = OHLCVDatasetStore(canonical_db)
        self.state_db = str(state_db)
        Path(self.state_db).parent.mkdir(parents=True, exist_ok=True)
        self.provider = provider or OKXMarketDataProvider(timeout_seconds=8)
        self.clock = clock
        self._stop = threading.Event()
        with self._connect() as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS backfill_state(
                    symbol TEXT NOT NULL, timeframe TEXT NOT NULL,
                    start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL,
                    next_end_ms INTEGER NOT NULL, completed INTEGER NOT NULL DEFAULT 0,
                    pages INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT NULL,
                    PRIMARY KEY(symbol,timeframe))"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS live_state(
                    symbol TEXT NOT NULL, timeframe TEXT NOT NULL,
                    last_closed_ms INTEGER, last_success_at REAL,
                    last_error_type TEXT, updated_at REAL NOT NULL,
                    PRIMARY KEY(symbol,timeframe))"""
            )

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.state_db, timeout=10)
        try:
            db.execute("PRAGMA busy_timeout=10000")
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _normalize_symbol(candles, symbol: str):
        normalized = symbol.strip().upper().replace("/", "")
        result = []
        for candle in candles:
            if candle.symbol.replace("-", "").replace("/", "").upper().removesuffix("SWAP") != normalized:
                raise ValueError("Provider returned candles for a different instrument")
            result.append(candle if candle.symbol.upper() == normalized else replace(candle, symbol=normalized))
        return result

    def _closed(self, candles, interval_ms: int):
        now_ms = int(self.clock() * 1000)
        return [
            candle for candle in candles
            if int(candle.timestamp.astimezone(UTC).timestamp() * 1000) + interval_ms <= now_ms
        ]

    def coverage(self, symbol: str, timeframe: str, start_ms: int, end_ms: int) -> dict[str, Any]:
        interval_ms = _timeframe_seconds(timeframe) * 1000
        candles = self.dataset.get_candles(symbol, timeframe)
        stamps = sorted(
            int(c.timestamp.astimezone(UTC).timestamp() * 1000)
            for c in candles
            if start_ms <= int(c.timestamp.astimezone(UTC).timestamp() * 1000) <= end_ms
        )
        expected = max(0, (end_ms - start_ms) // interval_ms + 1)
        present = set(stamps)
        expected_stamps = range(start_ms, end_ms + 1, interval_ms)
        missing = [stamp for stamp in expected_stamps if stamp not in present]
        return {
            "expected_candles": expected,
            "stored_candles": len(present),
            "missing_candles": len(missing),
            "coverage_pct": round(100.0 * len(present) / expected, 4) if expected else 100.0,
            "first_missing_ms": missing[0] if missing else None,
            "last_missing_ms": missing[-1] if missing else None,
            "range_start_ms": start_ms,
            "range_end_ms": end_ms,
        }

    def recover_range_gaps(
        self, symbol: str, timeframe: str, *, start_ms: int, end_ms: int,
        max_pages: int = 10,
    ) -> dict[str, Any]:
        """Recover missing timestamps across the full requested historical range."""
        interval_ms = _timeframe_seconds(timeframe) * 1000
        candles = self.dataset.get_candles(symbol, timeframe)
        present = {
            int(c.timestamp.astimezone(UTC).timestamp() * 1000)
            for c in candles
            if start_ms <= int(c.timestamp.astimezone(UTC).timestamp() * 1000) <= end_ms
        }
        missing = [stamp for stamp in range(start_ms, end_ms + 1, interval_ms) if stamp not in present]
        runs: list[list[int]] = []
        for stamp in missing:
            if runs and stamp == runs[-1][-1] + interval_ms:
                runs[-1].append(stamp)
            else:
                runs.append([stamp])
        chunks: list[list[int]] = []
        for run in runs:
            chunks.extend(run[index:index + 1000] for index in range(0, len(run), 1000))
        recovered = 0
        errors: list[str] = []
        attempted = 0
        for chunk in chunks[:max_pages]:
            attempted += 1
            try:
                page = self.provider.fetch_ohlcv(
                    symbol, timeframe, limit=len(chunk),
                    start_time_ms=chunk[0], end_time_ms=chunk[-1],
                )
                page = self._normalize_symbol(page, symbol)
                selected = self._closed(page, interval_ms)
                expected = set(chunk)
                selected = [
                    candle for candle in selected
                    if int(candle.timestamp.astimezone(UTC).timestamp() * 1000) in expected
                ]
                recovered += self.dataset.add_candles(selected)
            except Exception as exc:
                errors.append(type(exc).__name__)
        updated = self.coverage(symbol, timeframe, start_ms, end_ms)
        return {
            "gaps_found": len(runs), "pages_attempted": attempted,
            "candles_recovered": recovered,
            "missing_unresolved": updated["missing_candles"],
            "status": "HEALTHY" if updated["missing_candles"] == 0 else "GAPS_REMAIN",
            "errors": errors,
        }

    def historical_backfill(
        self,
        symbol: str,
        timeframe: str,
        *,
        start_at: datetime,
        end_at: datetime,
        page_limit: int = 1000,
        max_pages: int = 5,
    ) -> dict[str, Any]:
        """Resume backward-paginated historical collection over an explicit range."""
        sym = symbol.strip().upper().replace("/", "")
        if not sym.endswith("USDT"):
            raise ValueError("Only verified USDT linear contracts are accepted")
        if not 1 <= page_limit <= 1000 or max_pages < 1:
            raise ValueError("page_limit must be 1..1000 and max_pages must be positive")
        start_ms, end_ms = _utc_ms(start_at), _utc_ms(end_at)
        if start_ms > end_ms:
            raise ValueError("start_at must not be later than end_at")
        interval_ms = _timeframe_seconds(timeframe) * 1000
        if start_ms % interval_ms or end_ms % interval_ms:
            raise ValueError("start_at and end_at must align to UTC timeframe boundaries")
        if end_ms > int(self.clock() * 1000):
            raise ValueError("historical end_at cannot be in the future")
        with self._connect() as db:
            row = db.execute(
                "SELECT start_ms,end_ms,next_end_ms,completed,pages FROM backfill_state WHERE symbol=? AND timeframe=?",
                (sym, timeframe),
            ).fetchone()
            if row is None:
                cursor_ms = end_ms
                db.execute(
                    "INSERT INTO backfill_state VALUES(?,?,?,?,?,0,0,?)",
                    (sym, timeframe, start_ms, end_ms, cursor_ms, self.clock()),
                )
                completed, pages_total = 0, 0
            else:
                old_start, old_end, cursor_ms, completed, pages_total = row
                if (old_start, old_end) != (start_ms, end_ms):
                    raise ValueError("Backfill range differs from persisted checkpoint; use a new state DB for a new range")
        added_total = 0
        pages_this_run = 0
        stalled = False
        while not completed and pages_this_run < max_pages:
            page = self.provider.fetch_ohlcv(
                sym, timeframe, limit=page_limit,
                start_time_ms=start_ms, end_time_ms=cursor_ms,
            )
            page = self._normalize_symbol(page, sym)
            closed = self._closed(page, interval_ms)
            selected = [
                candle for candle in closed
                if start_ms <= int(candle.timestamp.astimezone(UTC).timestamp() * 1000) <= end_ms
            ]
            if not selected:
                stalled = True
                break
            selected.sort(key=lambda item: item.timestamp)
            added = self.dataset.add_candles(selected)
            added_total += added
            oldest_ms = int(selected[0].timestamp.astimezone(UTC).timestamp() * 1000)
            pages_this_run += 1
            pages_total += 1
            if oldest_ms <= start_ms:
                completed = 1
                next_cursor = start_ms
            elif oldest_ms >= cursor_ms:
                stalled = True
                break
            else:
                next_cursor = oldest_ms - 1
            with self._connect() as db:
                db.execute(
                    """UPDATE backfill_state SET next_end_ms=?,completed=?,pages=?,updated_at=?
                       WHERE symbol=? AND timeframe=?""",
                    (next_cursor, int(completed), pages_total, self.clock(), sym, timeframe),
                )
            cursor_ms = next_cursor
        gap_recovery = {"status": "NOT_RUN", "missing_unresolved": None}
        if completed:
            gap_recovery = self.recover_range_gaps(
                sym, timeframe, start_ms=start_ms, end_ms=end_ms,
                max_pages=max_pages,
            )
        cov = self.coverage(sym, timeframe, start_ms, end_ms)
        final_status = (
            "COMPLETED" if completed and cov["missing_candles"] == 0
            else "COMPLETED_WITH_GAPS" if completed
            else "STALLED" if stalled else "IN_PROGRESS"
        )
        return {
            "mode": "HISTORICAL_BACKFILL",
            "status": final_status,
            "gap_recovery": gap_recovery,
            "symbol": sym, "timeframe": timeframe,
            "pages_this_run": pages_this_run, "pages_total": pages_total,
            "added_this_run": added_total, "next_end_ms": cursor_ms,
            "coverage": cov,
            "live_collection_independent": True,
        }

    def recover_recent_gaps(self, symbol: str, timeframe: str, *, window_candles: int = 1000) -> dict[str, Any]:
        """Re-query missing intervals in the recent stored window; never fabricate bars."""
        interval_ms = _timeframe_seconds(timeframe) * 1000
        candles = self.dataset.get_candles(symbol, timeframe, limit=window_candles)
        stamps = [int(c.timestamp.astimezone(UTC).timestamp() * 1000) for c in candles]
        gaps = []
        for left, right in zip(stamps, stamps[1:]):
            delta = right - left
            missing = delta // interval_ms - 1
            if delta > interval_ms and delta % interval_ms == 0:
                gaps.append((left + interval_ms, right - 1, missing))
            elif delta != interval_ms:
                # A non-integral interval cannot be repaired by guessing timestamps.
                gaps.append((left + interval_ms, right - 1, max(1, missing)))
        recovered = 0
        unresolved = 0
        for start_ms, end_ms, expected_missing in gaps:
            if expected_missing > 1000:
                unresolved += expected_missing
                continue
            page = self.provider.fetch_ohlcv(
                symbol, timeframe, limit=min(1000, expected_missing),
                start_time_ms=start_ms, end_time_ms=end_ms,
            )
            page = self._normalize_symbol(page, symbol)
            selected = self._closed(page, interval_ms)
            expected = set(range(start_ms, end_ms + 1, interval_ms))
            selected = [
                c for c in selected
                if int(c.timestamp.astimezone(UTC).timestamp() * 1000) in expected
            ]
            recovered += self.dataset.add_candles(selected)
            found = {int(c.timestamp.astimezone(UTC).timestamp() * 1000) for c in selected}
            unresolved += len(expected - found)
        return {
            "gaps_found": len(gaps), "candles_recovered": recovered,
            "missing_unresolved": unresolved,
            "status": "HEALTHY" if unresolved == 0 else "GAPS_REMAIN",
        }

    def live_once(self, symbol: str, timeframe: str, *, limit: int = 1000) -> dict[str, Any]:
        """Fetch latest closed bars independently of historical backfill state."""
        sym = symbol.strip().upper().replace("/", "")
        if not sym.endswith("USDT") or not 1 <= limit <= 1000:
            raise ValueError("Invalid USDT symbol or candle limit")
        interval_ms = _timeframe_seconds(timeframe) * 1000
        candles = self.provider.fetch_ohlcv(sym, timeframe, limit=limit)
        candles = self._normalize_symbol(candles, sym)
        closed = self._closed(candles, interval_ms)
        latest_closed = max(closed, key=lambda item: item.timestamp) if closed else None
        temporal_report = audit_ohlcv_batch(
            [latest_closed] if latest_closed is not None else [],
            as_of=datetime.now(UTC),
            timeframe_seconds=interval_ms / 1000,
            max_closed_age_seconds=(interval_ms / 1000) * 3,
        )
        # Raw candles remain append-only even when provenance is insufficient.
        # PIT consumers must honor temporal_report.state before using this batch.
        added = self.dataset.add_candles(closed) if closed else 0
        gap_report = self.recover_recent_gaps(sym, timeframe, window_candles=limit)
        latest_ms = max(
            (int(c.timestamp.astimezone(UTC).timestamp() * 1000) for c in closed),
            default=None,
        )
        with self._connect() as db:
            db.execute(
                """INSERT INTO live_state(symbol,timeframe,last_closed_ms,last_success_at,last_error_type,updated_at)
                   VALUES(?,?,?,?,NULL,?) ON CONFLICT(symbol,timeframe) DO UPDATE SET
                   last_closed_ms=excluded.last_closed_ms,last_success_at=excluded.last_success_at,
                   last_error_type=NULL,updated_at=excluded.updated_at""",
                (sym, timeframe, latest_ms, self.clock(), self.clock()),
            )
        return {
            "mode": "LIVE_INCREMENTAL",
            "status": "RUNNING" if closed else "NO_CLOSED_CANDLES",
            "symbol": sym, "timeframe": timeframe,
            "fetched": len(candles), "closed": len(closed), "added": added,
            "latest_closed_ms": latest_ms, "gap_recovery": gap_report,
            "temporal_integrity": {
                "state": temporal_report.state,
                "observation_count": temporal_report.observation_count,
                "errors": list(temporal_report.errors),
                "warnings": list(temporal_report.warnings),
                "max_processing_latency_ms": temporal_report.max_processing_latency_ms,
            },
            "pit_eligible": temporal_report.state == "PASS",
            "historical_backfill_independent": True,
        }

    def run_live(self, symbols, timeframes, *, interval_seconds: int = 30, limit: int = 1000):
        if interval_seconds < 5:
            raise ValueError("live interval must be at least 5 seconds")
        self._stop.clear()
        while not self._stop.is_set():
            for symbol in symbols:
                for timeframe in timeframes:
                    if self._stop.is_set():
                        break
                    try:
                        result = self.live_once(symbol, timeframe, limit=limit)
                        print(result, flush=True)
                    except Exception as exc:
                        with self._connect() as db:
                            db.execute(
                                """INSERT INTO live_state(symbol,timeframe,last_closed_ms,last_success_at,last_error_type,updated_at)
                                   VALUES(?,?,NULL,NULL,?,?) ON CONFLICT(symbol,timeframe) DO UPDATE SET
                                   last_error_type=excluded.last_error_type,updated_at=excluded.updated_at""",
                                (str(symbol).upper(), timeframe, type(exc).__name__, self.clock()),
                            )
                        print({
                            "mode": "LIVE_INCREMENTAL", "status": "ERROR",
                            "symbol": symbol, "timeframe": timeframe,
                            "error_type": type(exc).__name__,
                        }, flush=True)
            self._stop.wait(interval_seconds)

    def stop(self):
        self._stop.set()
