"""Descriptive clock-drift statistics; no implicit thresholds or execution gates."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import UTC, datetime
from statistics import median
from typing import Any


def _percentile(values: Sequence[float], percentile: float) -> float:
    ordered = sorted(values)
    if not ordered:
        raise ValueError("percentile requires at least one value")
    position = (len(ordered) - 1) * percentile
    lower, upper = math.floor(position), math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def summarize_clock_samples(
    samples: Sequence[dict[str, Any]], *, now: datetime | None = None
) -> dict[str, Any]:
    """Summarize verified samples without classifying health or authorizing execution."""
    if not samples:
        return {
            "status": "UNKNOWN",
            "policy_status": "NOT_CONFIGURED",
            "sample_count": 0,
            "metrics": None,
            "diagnostic_only": True,
            "pit_certified": False,
            "pit_gate_passed": False,
            "execution_authorized": False,
        }
    parsed: list[tuple[datetime, float, float]] = []
    for sample in samples:
        if sample.get("provider") != "okx":
            raise ValueError("mixed or unsupported clock provider")
        try:
            recorded = datetime.fromisoformat(str(sample["recorded_at"]).replace("Z", "+00:00"))
            offset, rtt, uncertainty = (
                float(sample[key]) for key in ("offset_ms", "round_trip_ms", "uncertainty_ms")
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("invalid clock sample for monitoring") from exc
        if recorded.tzinfo is None or recorded.utcoffset() is None:
            raise ValueError("recorded_at must be timezone-aware")
        if not all(math.isfinite(value) for value in (offset, rtt, uncertainty)):
            raise ValueError("clock metrics must be finite")
        if rtt < 0 or uncertainty < 0 or not math.isclose(uncertainty, rtt / 2.0, abs_tol=0.011):
            raise ValueError("invalid RTT/uncertainty relationship")
        parsed.append((recorded.astimezone(UTC), offset, rtt))
    parsed.sort(key=lambda item: item[0])
    offsets, rtts = [item[1] for item in parsed], [item[2] for item in parsed]
    center = median(offsets)
    current = now or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    first_at, latest_at = parsed[0][0], parsed[-1][0]
    return {
        "status": "POLICY_NOT_CONFIGURED",
        "policy_status": "NOT_CONFIGURED",
        "sample_count": len(parsed),
        "classification": "NOT_EVALUATED",
        "thresholds": None,
        "metrics": {
            "offset_median_ms": round(center, 3),
            "offset_mad_ms": round(median([abs(value - center) for value in offsets]), 3),
            "offset_max_abs_ms": round(max(abs(value) for value in offsets), 3),
            "rtt_median_ms": round(median(rtts), 3),
            "rtt_p95_ms": round(_percentile(rtts, 0.95), 3),
            "window_span_seconds": round((latest_at - first_at).total_seconds(), 3),
            "latest_sample_age_seconds": round(
                (current.astimezone(UTC) - latest_at).total_seconds(), 3
            ),
            "latest_recorded_at": latest_at.isoformat(),
        },
        "diagnostic_only": True,
        "pit_certified": False,
        "pit_gate_passed": False,
        "execution_authorized": False,
    }
