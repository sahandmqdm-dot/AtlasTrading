"""Conservative, read-only-by-default evaluation of previously stored signals."""
from __future__ import annotations

import sqlite3
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from atlas.trading.signal_store import DEFAULT_DB as DEFAULT_SIGNALS_DB, SignalStore

DEFAULT_CANDLES_DB = Path(__file__).resolve().parents[2] / "runtime" / "state" / "research_90d_clean.sqlite3"
INTERVAL_MS = {
    "1m": 60_000, "3m": 180_000, "5m": 300_000, "15m": 900_000,
    "30m": 1_800_000, "1h": 3_600_000, "2h": 7_200_000,
    "4h": 14_400_000, "6h": 21_600_000, "12h": 43_200_000,
    "1d": 86_400_000,
}


def _timestamp_ms(value: str) -> int:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("naive candle timestamp")
    return int(parsed.astimezone(UTC).timestamp() * 1000)


def _closed_forward_candles(
    candles_db: str | Path, signal: dict[str, Any], *, horizon: int, now_ms: int
) -> tuple[list[dict[str, Any]], str | None, str | None]:
    timeframe = str(signal["timeframe"])
    interval = INTERVAL_MS.get(timeframe)
    if interval is None:
        return [], "unsupported_timeframe", None
    signal_ms = int(signal["signal_ts"])
    if signal_ms % interval:
        return [], "signal_timestamp_not_aligned", None
    db = sqlite3.connect(candles_db, timeout=8)
    db.row_factory = sqlite3.Row
    try:
        has_conflict_table = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='candle_conflicts'"
        ).fetchone() is not None
        conflict_filter = (
            " AND NOT EXISTS (SELECT 1 FROM candle_conflicts q "
            "WHERE q.symbol=candles.symbol AND q.timeframe=candles.timeframe "
            "AND q.timestamp=candles.timestamp AND q.source=candles.source)"
            if has_conflict_table else ""
        )
        rows = db.execute(
            "SELECT timestamp,high,low,close,source FROM candles "
            "WHERE symbol=? AND timeframe=?" + conflict_filter + " ORDER BY timestamp",
            (str(signal["symbol"]).upper(), timeframe),
        ).fetchall()
    finally:
        db.close()

    parsed: dict[int, sqlite3.Row] = {}
    try:
        for row in rows:
            stamp = _timestamp_ms(str(row["timestamp"]))
            if stamp in parsed:
                return [], "duplicate_candle_timestamp", None
            parsed[stamp] = row
    except (TypeError, ValueError, OverflowError):
        return [], "invalid_candle_timestamp", None

    # Signal timestamp denotes the opening time of the signal candle. Exclude
    # that candle entirely; only fully closed candles opened after it are valid.
    expected = signal_ms + interval
    selected: list[dict[str, Any]] = []
    sources: set[str] = set()
    for index in range(horizon):
        stamp = expected + index * interval
        row = parsed.get(stamp)
        if row is None:
            return [], "gap_or_insufficient_forward_history", None
        if stamp + interval > now_ms:
            return [], "forward_candle_not_closed", None
        try:
            high, low, close = (float(row[key]) for key in ("high", "low", "close"))
        except (TypeError, ValueError, OverflowError):
            return [], "invalid_ohlc", None
        if not all(map(lambda x: x > 0 and x < float("inf"), (high, low, close))) or high < low:
            return [], "invalid_ohlc", None
        source = str(row["source"]).strip().lower()
        if not source:
            return [], "missing_candle_source", None
        sources.add(source)
        selected.append({"timestamp_ms": stamp, "high": high, "low": low, "close": close})
    if len(sources) != 1:
        return [], "mixed_candle_sources", None
    return selected, None, next(iter(sources))


def evaluate_open_signal_history(
    *, signals_db: str | Path = DEFAULT_SIGNALS_DB,
    candles_db: str | Path = DEFAULT_CANDLES_DB,
    horizon: int = 48,
    now_ms: int | None = None,
    apply: bool = False,
) -> dict[str, Any]:
    """Evaluate stored OPEN signals; dry-run uses a temporary SQLite clone.

    No live exchange endpoints or credentials are used. The production signal DB
    is modified only when apply=True.
    """
    if isinstance(horizon, bool) or not isinstance(horizon, int) or not 1 <= horizon <= 10_000:
        raise ValueError("horizon must be an integer in 1..10000")
    current_ms = int(now_ms if now_ms is not None else datetime.now(UTC).timestamp() * 1000)
    signals_path = Path(signals_db)
    candles_path = Path(candles_db)
    if not signals_path.is_file() or not candles_path.is_file():
        raise FileNotFoundError("signals or candles database does not exist")

    source = sqlite3.connect(signals_path, timeout=8)
    source.row_factory = sqlite3.Row
    try:
        signal_rows = [dict(row) for row in source.execute(
            "SELECT * FROM signals WHERE status='OPEN' ORDER BY signal_ts,id"
        ).fetchall()]
    finally:
        source.close()

    eligible: list[tuple[dict[str, Any], list[dict[str, Any]], str]] = []
    skipped: list[dict[str, Any]] = []
    for signal in signal_rows:
        candles, reason, provider = _closed_forward_candles(
            candles_path, signal, horizon=horizon, now_ms=current_ms
        )
        if reason:
            skipped.append({"signal_id": signal["id"], "symbol": signal["symbol"], "reason": reason})
        else:
            eligible.append((signal, candles, str(provider)))

    results: list[dict[str, Any]] = []
    if apply:
        evaluator = SignalStore(signals_path)
        for signal, candles, provider in eligible:
            result = evaluator.evaluate(int(signal["id"]), candles, horizon=horizon)
            results.append({"signal_id": signal["id"], "symbol": signal["symbol"],
                            "source": provider, "outcome": result.get("outcome"),
                            "status": result.get("status"), "result_r": result.get("result_r"),
                            "mfe_r": result.get("mfe_r"), "mae_r": result.get("mae_r")})
    elif eligible:
        # SQLite backup API includes committed WAL pages and keeps the original DB untouched.
        with tempfile.TemporaryDirectory(prefix="atlas-signal-audit-") as temp_dir:
            clone_path = Path(temp_dir) / "signals-audit.sqlite3"
            src = sqlite3.connect(signals_path)
            dst = sqlite3.connect(clone_path)
            try:
                src.backup(dst)
            finally:
                dst.close(); src.close()
            evaluator = SignalStore(clone_path)
            for signal, candles, provider in eligible:
                result = evaluator.evaluate(int(signal["id"]), candles, horizon=horizon)
                results.append({"signal_id": signal["id"], "symbol": signal["symbol"],
                                "source": provider, "outcome": result.get("outcome"),
                                "status": result.get("status"), "result_r": result.get("result_r"),
                                "mfe_r": result.get("mfe_r"), "mae_r": result.get("mae_r")})

    counts: dict[str, int] = {}
    for item in results:
        label = str(item.get("outcome") or item.get("status") or "UNKNOWN")
        counts[label] = counts.get(label, 0) + 1
    return {
        "mode": "apply" if apply else "dry_run",
        "signals_db": str(signals_path), "candles_db": str(candles_path),
        "horizon_bars": horizon, "open_signals_seen": len(signal_rows),
        "eligible_count": len(eligible), "evaluated_count": len(results),
        "outcome_counts": counts, "results": results, "skipped": skipped,
        "warning": "Historical signal outcomes are not proof of forecast skill or net profitability; fees, funding, spread and slippage are not included.",
    }
