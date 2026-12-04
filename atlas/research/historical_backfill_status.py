"""Read-only, source-isolated coverage report for bounded historical candle windows."""
from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

TIMEFRAME_SECONDS = {"1m": 60, "5m": 300, "15m": 900}
COLLECTOR_FINALIZATION_GRACE_SECONDS = 120


def build_historical_backfill_status(
    database: str | Path,
    symbols: tuple[str, ...] = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT"),
    *,
    timeframes: tuple[str, ...] = ("1m", "15m"),
    source: str = "bitget",
    now: datetime | None = None,
    hours: int = 168,
) -> dict:
    """Report archive coverage and current freshness without mixing venues."""
    if not symbols or not timeframes or any(tf not in TIMEFRAME_SECONDS for tf in timeframes):
        raise ValueError("symbols and supported timeframes are required")
    if not source or source.strip().lower() != source:
        raise ValueError("source must be a normalized provider identifier")
    if isinstance(hours, bool) or not isinstance(hours, int) or not 1 <= hours <= 2160:
        raise ValueError("hours must be an integer from 1 to 2160")
    now = now or datetime.now(UTC)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    now = now.astimezone(UTC)
    cutoff = now - timedelta(hours=hours)
    path = Path(database).resolve()
    if not path.is_file():
        raise FileNotFoundError("historical research database is missing")

    reports = []
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=3) as db:
        has_conflict_table = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='candle_conflicts'"
        ).fetchone() is not None
        conflict_filter = (
            " AND NOT EXISTS (SELECT 1 FROM candle_conflicts q "
            "WHERE q.symbol=candles.symbol AND q.timeframe=candles.timeframe "
            "AND q.timestamp=candles.timestamp AND q.source=candles.source)"
            if has_conflict_table else ""
        )
        for symbol in symbols:
            normalized_symbol = str(symbol).strip().upper()
            if not normalized_symbol:
                raise ValueError("symbol cannot be empty")
            for timeframe in timeframes:
                interval = TIMEFRAME_SECONDS[timeframe]
                rows = db.execute(
                    "SELECT timestamp FROM candles WHERE symbol=? AND timeframe=? AND source=? "
                    "AND timestamp>=? AND timestamp<=?" + conflict_filter + " ORDER BY timestamp",
                    (normalized_symbol, timeframe, source, cutoff.isoformat(), now.isoformat()),
                ).fetchall()
                stamps = []
                for (raw_stamp,) in rows:
                    stamp = datetime.fromisoformat(raw_stamp)
                    if stamp.tzinfo is None or stamp.utcoffset() is None:
                        continue
                    stamp = stamp.astimezone(UTC)
                    if stamp + timedelta(seconds=interval) <= now - timedelta(seconds=3):
                        stamps.append(stamp)
                gaps = []
                for left, right in zip(stamps, stamps[1:]):
                    delta = (right - left).total_seconds()
                    if delta > interval:
                        gaps.append(max(0, int(delta // interval) - 1))
                conflict_count = db.execute(
                    "SELECT COUNT(DISTINCT timestamp) FROM candle_conflicts "
                    "WHERE symbol=? AND timeframe=? AND source=? AND timestamp>=? AND timestamp<=?",
                    (normalized_symbol, timeframe, source, cutoff.isoformat(), now.isoformat()),
                ).fetchone()[0] if has_conflict_table else 0
                expected = max(1, int(hours * 3600 // interval))
                count = len(stamps)
                coverage = min(100.0, count / expected * 100)
                latest = stamps[-1] if stamps else None
                age = max(0.0, (now - (latest + timedelta(seconds=interval))).total_seconds()) if latest else None
                history_status = "MISSING" if not count else (
                    "COMPLETE" if coverage >= 99.5 and not gaps else "PARTIAL"
                )
                freshness = "UNAVAILABLE" if age is None else (
                    "FRESH" if age <= interval * 2 + COLLECTOR_FINALIZATION_GRACE_SECONDS else "STALE"
                )
                reports.append({
                    "symbol": normalized_symbol, "timeframe": timeframe, "source": source,
                    "requested_hours": hours, "expected_bars": expected,
                    "observed_closed_bars": count, "coverage_pct": round(coverage, 2),
                    "missing_intervals": sum(gaps), "conflict_count": int(conflict_count),
                    "max_gap_seconds": (
                        max((int((right - left).total_seconds()) for left, right in zip(stamps, stamps[1:])
                             if (right - left).total_seconds() > interval), default=0)
                    ),
                    "oldest": stamps[0].isoformat() if stamps else None,
                    "newest": latest.isoformat() if latest else None,
                    "age_seconds": round(age, 2) if age is not None else None,
                    "history_status": history_status, "freshness": freshness,
                    "execution_authorized": False,
                })
    complete = sum(item["history_status"] == "COMPLETE" for item in reports)
    return {
        "status": "ok", "source": source, "requested_hours": hours,
        "as_of": now.isoformat(), "candidate_count": len(reports),
        "complete_count": complete, "partial_count": sum(x["history_status"] == "PARTIAL" for x in reports),
        "missing_count": sum(x["history_status"] == "MISSING" for x in reports),
        "fresh_count": sum(x["freshness"] == "FRESH" for x in reports),
        "conflict_count": sum(x["conflict_count"] for x in reports),
        "reports": reports, "execution_authorized": False, "dispatch_enabled": False,
    }
