"""Strict validation gate for market candle inputs; fail closed before indicators."""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite
from typing import Iterable

@dataclass(frozen=True, slots=True)
class IntegrityReport:
    valid: bool
    errors: tuple[str, ...]
    warnings: tuple[str, ...]

def validate_candles(candles: Iterable[object], *, now: datetime | None = None,
                    max_future_seconds: float = 5.0, require_monotonic: bool = True) -> IntegrityReport:
    rows = list(candles)
    errors: list[str] = []
    warnings: list[str] = []
    if not rows:
        return IntegrityReport(False, ("empty candle set",), ())
    clock = now or datetime.now(timezone.utc)
    if clock.tzinfo is None or clock.utcoffset() is None:
        return IntegrityReport(False, ("now must be timezone-aware",), ())
    seen: set[datetime] = set()
    prior: datetime | None = None
    symbols: set[str] = set()
    timeframes: set[str] = set()
    sources: set[str] = set()
    for i, c in enumerate(rows):
        ts = getattr(c, "timestamp", None)
        if not isinstance(ts, datetime) or ts.tzinfo is None or ts.utcoffset() is None:
            errors.append(f"row {i}: timestamp must be timezone-aware")
            continue
        if ts in seen:
            errors.append(f"row {i}: duplicate timestamp")
        seen.add(ts)
        if require_monotonic and prior is not None and ts <= prior:
            errors.append(f"row {i}: timestamps are not strictly increasing")
        prior = ts
        if (ts - clock).total_seconds() > max_future_seconds:
            errors.append(f"row {i}: timestamp is in the future")
        vals = {k: getattr(c, k, None) for k in ("open", "high", "low", "close", "volume")}
        for k, v in vals.items():
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not isfinite(float(v)):
                errors.append(f"row {i}: {k} must be finite numeric")
        try:
            o,h,l,cl,vol = (float(vals[k]) for k in ("open","high","low","close","volume"))
            if min(o,h,l,cl) <= 0: errors.append(f"row {i}: OHLC must be positive")
            if h < max(o,cl,l): errors.append(f"row {i}: high violates OHLC bounds")
            if l > min(o,cl,h): errors.append(f"row {i}: low violates OHLC bounds")
            if vol < 0: errors.append(f"row {i}: volume cannot be negative")
        except (TypeError, ValueError, OverflowError):
            pass
        for key, target in (("symbol",symbols),("timeframe",timeframes),("source",sources)):
            value = getattr(c,key,None)
            if not isinstance(value,str) or not value.strip():
                errors.append(f"row {i}: {key} missing")
            else: target.add(value)
    if len(symbols)>1: errors.append("mixed symbols")
    if len(timeframes)>1: errors.append("mixed timeframes")
    if len(sources)>1: errors.append("mixed market-data sources")
    return IntegrityReport(not errors, tuple(errors), tuple(warnings))
