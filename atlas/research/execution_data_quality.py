"""Quality and coverage diagnostics for forward top-of-book observations."""
from __future__ import annotations

from datetime import UTC, datetime
from math import ceil
from statistics import median
from typing import Iterable


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("quality report timestamps must be timezone-aware")
    return value.astimezone(UTC)


def summarize_order_book_coverage(
    rows: Iterable[dict],
    *,
    symbol: str,
    expected_interval_seconds: float = 30.0,
    min_hours: float = 168.0,
    min_density: float = 0.80,
    max_gap_seconds: float = 600.0,
    now: datetime | None = None,
    stale_after_seconds: float = 120.0,
    expected_source: str = "bitget",
) -> dict:
    """Summarize timestamp coverage; never interpolates or fabricates snapshots."""
    if expected_interval_seconds <= 0 or min_hours < 0:
        raise ValueError("interval must be positive and min_hours non-negative")
    if not 0 <= min_density <= 1 or max_gap_seconds <= 0 or stale_after_seconds <= 0:
        raise ValueError("density must be 0..1 and gap/staleness thresholds positive")
    if not isinstance(expected_source, str) or not expected_source.strip():
        raise ValueError("expected_source must be a non-empty provider identifier")
    expected_source = expected_source.strip().lower()
    ordered = sorted(rows, key=lambda row: _utc(row["timestamp"]))
    timestamps = [_utc(row["timestamp"]) for row in ordered]
    sources = sorted({str(row.get("source", "")).lower() for row in ordered})
    gaps = [(b - a).total_seconds() for a, b in zip(timestamps, timestamps[1:])]
    first = timestamps[0] if timestamps else None
    last = timestamps[-1] if timestamps else None
    reference_now = _utc(now or datetime.now(UTC))
    duration = max(0.0, (last - first).total_seconds()) if first and last else 0.0
    expected = (duration / expected_interval_seconds) + 1 if timestamps else 0.0
    density = min(1.0, len(timestamps) / expected) if expected else 0.0
    age = max(0.0, (reference_now - last).total_seconds()) if last else None
    max_gap = max(gaps) if gaps else 0.0
    p95_gap = sorted(gaps)[min(len(gaps) - 1, ceil(0.95 * len(gaps)) - 1)] if gaps else 0.0
    duplicates = len(timestamps) - len(set(timestamps))
    duration_hours = duration / 3600.0
    stale = age is None or age > stale_after_seconds
    reasons = []
    if len(timestamps) < 2:
        reasons.append("insufficient_snapshots")
    if duration_hours < min_hours:
        reasons.append("insufficient_forward_duration")
    if density < min_density:
        reasons.append("low_observation_density")
    if max_gap > max_gap_seconds:
        reasons.append("excessive_collection_gap")
    if stale:
        reasons.append("collector_stale_or_stopped")
    if duplicates:
        reasons.append("duplicate_timestamps")
    if sources != [expected_source]:
        reasons.append("unexpected_or_mixed_source")
    return {
        "symbol": symbol.upper(),
        "snapshot_count": len(timestamps),
        "first_timestamp": first.isoformat() if first else None,
        "last_timestamp": last.isoformat() if last else None,
        "duration_hours": round(duration_hours, 4),
        "expected_interval_seconds": expected_interval_seconds,
        "expected_observations": round(expected, 2),
        "observation_density": round(density, 4),
        "median_gap_seconds": round(median(gaps), 3) if gaps else None,
        "p95_gap_seconds": round(p95_gap, 3) if gaps else None,
        "max_gap_seconds": round(max_gap, 3),
        "staleness_seconds": round(age, 3) if age is not None else None,
        "sources": sources,
        "expected_source": expected_source,
        "duplicate_timestamps": duplicates,
        "eligible_for_spread_oos": not reasons,
        "reasons_not_eligible": reasons,
        "note": "Coverage diagnostics only; snapshots are point-in-time observations, not reconstructed historical quotes.",
    }


def build_execution_data_quality_report(
    store,
    symbols: Iterable[str],
    *,
    expected_interval_seconds: float = 30.0,
    min_hours: float = 168.0,
    min_density: float = 0.80,
    max_gap_seconds: float = 600.0,
    now: datetime | None = None,
    start: datetime | None = None,
    expected_source: str = "bitget",
) -> dict:
    reports = [
        summarize_order_book_coverage(
            store.get_order_book_snapshots(symbol, start=start, source=expected_source),
            symbol=symbol,
            expected_interval_seconds=expected_interval_seconds,
            min_hours=min_hours,
            min_density=min_density,
            max_gap_seconds=max_gap_seconds,
            now=now,
            expected_source=expected_source,
        )
        for symbol in symbols
    ]
    return {
        "schema_version": 1,
        "generated_at": _utc(now or datetime.now(UTC)).isoformat(),
        "collection_window_start": _utc(start).isoformat() if start else None,
        "status": "eligible" if reports and all(r["eligible_for_spread_oos"] for r in reports) else "collecting",
        "policy": {
            "expected_interval_seconds": expected_interval_seconds,
            "minimum_duration_hours": min_hours,
            "minimum_observation_density": min_density,
            "maximum_gap_seconds": max_gap_seconds,
            "stale_after_seconds": 120.0,
            "source": expected_source.strip().lower(),
        },
        "symbols": reports,
        "warning": "Do not use these snapshots for historical periods before their actual exchange timestamps. No interpolation or backfill is permitted.",
    }
