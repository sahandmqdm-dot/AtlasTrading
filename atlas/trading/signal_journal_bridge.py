"""Bridge fully gated Chief Intelligence paper candidates into the prediction journal.

This records research predictions only. It never creates or authorizes orders.
ETA fields remain unset until calibrated timing forecasts exist.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from math import isfinite
from typing import Any

from atlas.trading.signal_store import SignalStore

_TIMEFRAME_SECONDS = {
    "1m": 60, "3m": 180, "5m": 300, "15m": 900,
    "30m": 1800, "1h": 3600, "2h": 7200, "4h": 14400, "1d": 86400,
}


def _positive(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if isfinite(number) and number > 0 else None


def record_paper_candidate(
    scan: Any,
    chief_decision: Any,
    risk_report: Any,
    *,
    store: SignalStore | None = None,
) -> int | None:
    """Persist one prediction per confirmed candle only after every final gate passes."""
    if scan is None or chief_decision is None or risk_report is None:
        return None
    if getattr(chief_decision, "status", None) != "PAPER_CANDIDATE":
        return None
    if getattr(chief_decision, "recommendation", None) not in {"BUY", "SELL"}:
        return None
    if getattr(chief_decision, "execution_authorization", "NONE") != "NONE":
        return None
    if getattr(scan, "data_quality", None) is None or not scan.data_quality.allowed:
        return None
    final = getattr(scan, "final_decision", None)
    consensus = getattr(scan, "consensus", None)
    scenarios = getattr(scan, "scenarios", None)
    if final is None or final.status != "DECIDED":
        return None
    side = getattr(chief_decision, "direction", None)
    if side not in {"LONG", "SHORT"} or final.side != side:
        return None
    if getattr(getattr(consensus, "side", None), "value", None) != side:
        return None
    if not getattr(consensus, "eligible", False) or getattr(consensus, "veto", True):
        return None
    if not getattr(risk_report, "allowed", False):
        return None
    if getattr(risk_report, "status", None) not in {"NORMAL", "WARNING"}:
        return None
    if str(getattr(risk_report, "symbol", "")).upper() != str(scan.symbol).upper():
        return None
    risk_direction = getattr(getattr(risk_report, "direction", None), "value", getattr(risk_report, "direction", None))
    if risk_direction != side:
        return None
    if scenarios is None or getattr(scenarios, "setup_status", None) != "READY":
        return None
    candidate = getattr(getattr(scenarios, "candidate", None), "value", None)
    if candidate != side:
        return None

    timeframe = str(getattr(scan, "timeframe", "")).lower()
    interval = _TIMEFRAME_SECONDS.get(timeframe)
    candle_time = getattr(scan, "latest_timestamp", None)
    if interval is None or not isinstance(candle_time, datetime):
        return None
    if candle_time.tzinfo is None or candle_time.utcoffset() is None:
        return None

    plan = getattr(scenarios, "long" if side == "LONG" else "short", None)
    entry = _positive(getattr(chief_decision, "entry", None))
    stop = _positive(getattr(chief_decision, "stop_loss", None))
    tp2 = _positive(getattr(chief_decision, "take_profit", None))
    tp1 = _positive(getattr(plan, "take_profit_1", None)) if plan is not None else None
    plan_tp2 = _positive(getattr(plan, "take_profit_2", None)) if plan is not None else None
    plan_entry = _positive(getattr(plan, "entry", None)) if plan is not None else None
    plan_stop = _positive(getattr(plan, "stop_loss", None)) if plan is not None else None
    score = getattr(chief_decision, "evidence_strength_score", None)
    if any(value is None for value in (entry, stop, tp1, tp2, plan_tp2, plan_entry, plan_stop)):
        return None
    if not isinstance(score, (int, float)) or isinstance(score, bool) or not isfinite(float(score)):
        return None
    if not (
        abs(entry - plan_entry) <= max(1e-9, abs(entry) * 1e-8)
        and abs(stop - plan_stop) <= max(1e-9, abs(stop) * 1e-8)
        and abs(tp2 - plan_tp2) <= max(1e-9, abs(tp2) * 1e-8)
    ):
        return None
    if side == "LONG" and not stop < entry < tp1 < tp2:
        return None
    if side == "SHORT" and not tp2 < tp1 < entry < stop:
        return None

    # latest_timestamp is the candle open; the deterministic issue point is its close.
    issued_at = candle_time + timedelta(seconds=interval)
    signal_ts_ms = int(issued_at.timestamp() * 1000)
    reasons = list(getattr(chief_decision, "supporting_evidence", ()))
    reasons.extend(getattr(final, "reasoning", ()))
    payload = {
        "symbol": str(scan.symbol),
        "timeframe": timeframe,
        "direction": side,
        "entry_reference": entry,
        "stop_loss": stop,
        "take_profit": tp2,
        "confidence_score": float(score),
        "reasons": reasons,
        "provider": str(getattr(scan, "source", "")),
        "exchange_candle_timestamp_ms": signal_ts_ms,
        "targets": [
            {"key": "TP1", "price": tp1},
            {"key": "TP2", "price": tp2},
        ],
        # No expected ETA/expiry is fabricated. Target timing remains UNCONFIGURED
        # until a calibrated forecast model supplies an ex-ante time interval.
    }
    journal = store or SignalStore()
    return journal.record(payload, cooldown_seconds=0)


def evaluate_scan_targets(scan: Any, candles: Any, *, store: SignalStore) -> int:
    """Evaluate journal targets only when the entire post-signal candle path is contiguous.

    Missing the first post-signal candle or any later interval means the path is
    unknowable at candle granularity; in that case the journal is left untouched.
    """
    if scan is None or store is None:
        return 0
    if getattr(scan, "data_quality", None) is None or not scan.data_quality.allowed:
        return 0
    timeframe = str(getattr(scan, "timeframe", "")).lower()
    interval = _TIMEFRAME_SECONDS.get(timeframe)
    if interval is None:
        return 0
    interval_ms = interval * 1000

    normalized = []
    for candle in candles or ():
        stamp = getattr(candle, "timestamp", None)
        if isinstance(candle, dict):
            stamp = candle.get("timestamp")
            high, low, close = candle.get("high"), candle.get("low"), candle.get("close")
            symbol = candle.get("symbol")
            candle_timeframe = candle.get("timeframe")
        else:
            high, low, close = (
                getattr(candle, "high", None),
                getattr(candle, "low", None),
                getattr(candle, "close", None),
            )
            symbol = getattr(candle, "symbol", None)
            candle_timeframe = getattr(candle, "timeframe", None)
        if str(symbol).upper() != str(scan.symbol).upper() or str(candle_timeframe).lower() != timeframe:
            return 0
        if not isinstance(stamp, datetime) or stamp.tzinfo is None or stamp.utcoffset() is None:
            return 0
        try:
            row = {
                "timestamp_ms": int(stamp.timestamp() * 1000),
                "high": float(high), "low": float(low), "close": float(close),
            }
        except (TypeError, ValueError, OverflowError):
            return 0
        if not all(isfinite(row[key]) for key in ("high", "low", "close")):
            return 0
        if row["low"] <= 0 or row["high"] < row["low"] or not row["low"] <= row["close"] <= row["high"]:
            return 0
        normalized.append(row)

    normalized.sort(key=lambda row: row["timestamp_ms"])
    stamps = [row["timestamp_ms"] for row in normalized]
    if not normalized or len(stamps) != len(set(stamps)):
        return 0
    scan_latest = getattr(scan, "latest_timestamp", None)
    if not isinstance(scan_latest, datetime) or scan_latest.tzinfo is None:
        return 0
    if stamps[-1] != int(scan_latest.timestamp() * 1000):
        return 0

    terminal = {
        "HIT_UNSCORED", "STOP_BEFORE_TARGET", "AMBIGUOUS",
        "EARLY", "ON_TIME", "LATE", "AFTER_EXPIRY",
    }
    evaluated = 0
    for signal in store.history(limit=500):
        if (
            signal["symbol"] != str(scan.symbol).upper()
            or signal["timeframe"] != timeframe
        ):
            continue
        targets = store.target_history(signal["id"])
        if not targets or all(row["temporal_status"] in terminal for row in targets):
            continue
        future = [row for row in normalized if row["timestamp_ms"] >= int(signal["signal_ts"])]
        # Signal timestamp is the previous confirmed candle close. The first
        # post-signal candle must begin exactly there; otherwise early path data
        # may be missing and a later TP touch cannot be safely attributed.
        if not future or future[0]["timestamp_ms"] != int(signal["signal_ts"]):
            continue
        future_stamps = [row["timestamp_ms"] for row in future]
        if any(right - left != interval_ms for left, right in zip(future_stamps, future_stamps[1:])):
            continue
        store.evaluate_targets(signal["id"], normalized, include_signal_timestamp=True)
        evaluated += 1
    return evaluated
