"""Conservative quality grading for archived decision samples."""
from __future__ import annotations
from collections import Counter
from typing import Iterable

MIN_RECORDS = 30
MIN_DISTINCT_TIMESTAMPS = 30
MIN_SYMBOLS = 3
MIN_TIMEFRAMES = 2
MAX_TIMESTAMP_CONCENTRATION = 0.20

def assess_decision_quality(rows: Iterable[dict]) -> dict:
    data = list(rows)
    count = len(data)
    symbols = {str(r.get("symbol") or "").strip().upper() for r in data if r.get("symbol")}
    timeframes = {str(r.get("timeframe") or "").strip() for r in data if r.get("timeframe")}
    timestamps = {str(r.get("timestamp") or "") for r in data if r.get("timestamp")}
    prices = {float(r["price"]) for r in data if r.get("price") is not None}

    # Multiple symbols naturally share candle timestamps. Concentration must be
    # measured per (symbol, timeframe, provider, candle), not by timestamp alone.
    identity_counts = Counter()
    for row in data:
        timestamp = str(row.get("timestamp") or "")
        if not timestamp:
            continue
        identity = (
            str(row.get("symbol") or "UNKNOWN").strip().upper(),
            str(row.get("timeframe") or "UNKNOWN").strip(),
            str(row.get("provider") or "UNKNOWN").strip().lower(),
            timestamp,
        )
        identity_counts[identity] += 1
    duplicate_groups = sum(1 for value in identity_counts.values() if value > 1)
    duplicate_records = sum(value - 1 for value in identity_counts.values() if value > 1)
    max_group_size = max(identity_counts.values(), default=0)
    concentration = (max_group_size / count) if count else 0.0

    reasons = []
    if count < MIN_RECORDS:
        reasons.append(f"sample too small: {count}/{MIN_RECORDS} records")
    if len(timestamps) < MIN_DISTINCT_TIMESTAMPS:
        reasons.append(f"insufficient temporal diversity: {len(timestamps)}/{MIN_DISTINCT_TIMESTAMPS} timestamps")
    if len(symbols) < MIN_SYMBOLS:
        reasons.append(f"insufficient symbol coverage: {len(symbols)}/{MIN_SYMBOLS} symbols")
    if len(timeframes) < MIN_TIMEFRAMES:
        reasons.append(f"insufficient timeframe coverage: {len(timeframes)}/{MIN_TIMEFRAMES} timeframes")
    if duplicate_records:
        reasons.append(f"duplicate market snapshots: {duplicate_records} extra records across {duplicate_groups} repeated market/provider/candle keys")
    if concentration > MAX_TIMESTAMP_CONCENTRATION:
        reasons.append(f"duplicate-key concentration too high: {concentration:.1%}")

    status = "HEALTHY" if not reasons else (
        "SUSPECT" if count >= MIN_RECORDS and concentration > MAX_TIMESTAMP_CONCENTRATION else "INSUFFICIENT"
    )
    return {
        "status": status,
        "record_count": count,
        "symbol_count": len(symbols),
        "timeframe_count": len(timeframes),
        "distinct_prices": len(prices),
        "distinct_decision_timestamps": len(timestamps),
        "timestamp_concentration": round(concentration, 4),
        "duplicate_market_keys": duplicate_groups,
        "duplicate_record_count": duplicate_records,
        "max_records_per_market_key": max_group_size,
        "thresholds": {
            "min_records": MIN_RECORDS,
            "min_timestamps": MIN_DISTINCT_TIMESTAMPS,
            "min_symbols": MIN_SYMBOLS,
            "min_timeframes": MIN_TIMEFRAMES,
            "max_timestamp_concentration": MAX_TIMESTAMP_CONCENTRATION,
        },
        "reasons": reasons,
    }
