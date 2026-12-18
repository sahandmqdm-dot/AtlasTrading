"""Fail-closed local clock health policy; never certifies point-in-time data."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from statistics import median
from typing import Any

POLICY = {
    "minimum_samples": 5,
    "minimum_window_seconds": 20.0,
    "maximum_sample_age_seconds": 60.0,
    "maximum_last_sync_age_seconds": 300.0,
    "maximum_absolute_offset_ms": 100.0,
    "maximum_uncertainty_ms": 100.0,
    "maximum_round_trip_ms": 500.0,
    "allowed_providers": ("timeapi_io",),
}


def evaluate_time_health_gate(
    samples: Sequence[Mapping[str, Any]],
    windows_time: Mapping[str, Any],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Evaluate local clock suitability for timestamping, never PIT certification.

    Windows Time must report a recent successful NTP sync and a non-CMOS source.
    Independent HTTPS observations must be fresh, low-latency, stable and span
    a minimum window. All failures are explicit and fail closed.
    """
    current = now or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    current = current.astimezone(UTC)
    reasons: list[str] = []

    synced = windows_time.get("synchronized") is True
    source = str(windows_time.get("source") or "").strip()
    if not synced:
        reasons.append("WINDOWS_TIME_NOT_SYNCHRONIZED")
    if not source or "local cmos" in source.lower() or source.lower() in {"unknown", "unspecified"}:
        reasons.append("WINDOWS_TIME_SOURCE_UNTRUSTED")
    try:
        stratum = int(windows_time.get("stratum"))
    except (TypeError, ValueError):
        stratum = 0
    if not 1 <= stratum <= 15:
        reasons.append("WINDOWS_TIME_STRATUM_INVALID")
    try:
        last_sync = datetime.fromisoformat(
            str(windows_time.get("last_successful_sync_at", "")).replace("Z", "+00:00")
        )
        if last_sync.tzinfo is None or last_sync.utcoffset() is None:
            raise ValueError
        last_sync_age = (current - last_sync.astimezone(UTC)).total_seconds()
        if last_sync_age < 0 or last_sync_age > POLICY["maximum_last_sync_age_seconds"]:
            reasons.append("WINDOWS_TIME_SYNC_STALE")
    except (TypeError, ValueError):
        last_sync_age = None
        reasons.append("WINDOWS_TIME_LAST_SYNC_MISSING")

    parsed: list[tuple[datetime, float, float, float]] = []
    for sample in samples:
        if str(sample.get("provider", "")).lower() not in POLICY["allowed_providers"]:
            continue
        try:
            recorded = datetime.fromisoformat(
                str(sample["recorded_at"]).replace("Z", "+00:00")
            )
            offset = float(sample["offset_ms"])
            rtt = float(sample["round_trip_ms"])
            uncertainty = float(sample["uncertainty_ms"])
        except (KeyError, TypeError, ValueError):
            reasons.append("HTTPS_SAMPLE_INVALID")
            continue
        if recorded.tzinfo is None or recorded.utcoffset() is None:
            reasons.append("HTTPS_SAMPLE_TIMEZONE_INVALID")
            continue
        if not all(math.isfinite(value) for value in (offset, rtt, uncertainty)):
            reasons.append("HTTPS_SAMPLE_NONFINITE")
            continue
        if rtt < 0 or uncertainty < rtt / 2.0:
            reasons.append("HTTPS_SAMPLE_UNCERTAINTY_INVALID")
            continue
        parsed.append((recorded.astimezone(UTC), offset, rtt, uncertainty))

    parsed.sort(key=lambda item: item[0])
    if len(parsed) < POLICY["minimum_samples"]:
        reasons.append("HTTPS_SAMPLE_COUNT_INSUFFICIENT")
    metrics: dict[str, Any] = {
        "sample_count": len(parsed),
        "sample_span_seconds": None,
        "latest_sample_age_seconds": None,
        "offset_median_ms": None,
        "offset_max_abs_ms": None,
        "uncertainty_max_ms": None,
        "round_trip_max_ms": None,
        "windows_last_sync_age_seconds": (
            round(last_sync_age, 3) if last_sync_age is not None else None
        ),
    }
    if parsed:
        times = [item[0] for item in parsed]
        offsets = [item[1] for item in parsed]
        rtts = [item[2] for item in parsed]
        uncertainties = [item[3] for item in parsed]
        span = (times[-1] - times[0]).total_seconds()
        age = (current - times[-1]).total_seconds()
        metrics.update({
            "sample_span_seconds": round(span, 3),
            "latest_sample_age_seconds": round(age, 3),
            "offset_median_ms": round(median(offsets), 3),
            "offset_max_abs_ms": round(max(abs(value) for value in offsets), 3),
            "uncertainty_max_ms": round(max(uncertainties), 3),
            "round_trip_max_ms": round(max(rtts), 3),
        })
        if span < POLICY["minimum_window_seconds"]:
            reasons.append("HTTPS_SAMPLE_WINDOW_TOO_SHORT")
        if age < 0 or age > POLICY["maximum_sample_age_seconds"]:
            reasons.append("HTTPS_SAMPLE_STALE")
        if max(abs(value) for value in offsets) > POLICY["maximum_absolute_offset_ms"]:
            reasons.append("CLOCK_OFFSET_OUT_OF_TOLERANCE")
        if max(uncertainties) > POLICY["maximum_uncertainty_ms"]:
            reasons.append("CLOCK_UNCERTAINTY_TOO_HIGH")
        if max(rtts) > POLICY["maximum_round_trip_ms"]:
            reasons.append("CLOCK_ROUND_TRIP_TOO_HIGH")

    reasons = list(dict.fromkeys(reasons))
    passed = not reasons
    return {
        "schema": "atlas.local-time-health-gate.v1",
        "status": "PASS_FOR_LOCAL_TIMESTAMPING" if passed else "BLOCKED",
        "timestamp_ingestion_allowed": passed,
        "reasons": reasons,
        "metrics": metrics,
        "policy": dict(POLICY),
        "diagnostic_only": True,
        "pit_certified": False,
        "pit_gate_passed": False,
        "execution_authorized": False,
    }


def parse_w32tm_status(output: str, *, now: datetime | None = None) -> dict[str, Any]:
    """Parse the Windows Time status text conservatively; unknown fields fail closed."""
    import re

    current = now or datetime.now(UTC)
    leap = re.search(r"Leap Indicator:\s*(\d+)", output, re.IGNORECASE)
    stratum_match = re.search(r"Stratum:\s*(\d+)", output, re.IGNORECASE)
    source_match = re.search(r"Source:\s*(.+)", output, re.IGNORECASE)
    sync_match = re.search(
        r"Last Successful Sync Time:\s*(.+)", output, re.IGNORECASE
    )
    poll_match = re.search(
        r"Poll Interval:\s*\d+\s*\((\d+)s\)", output, re.IGNORECASE
    )
    root_delay_match = re.search(r"Root Delay:\s*([0-9.]+)s", output, re.IGNORECASE)
    root_dispersion_match = re.search(r"Root Dispersion:\s*([0-9.]+)s", output, re.IGNORECASE)
    source = source_match.group(1).strip() if source_match else ""
    stratum = int(stratum_match.group(1)) if stratum_match else 0
    sync_value = sync_match.group(1).strip() if sync_match else ""
    last_sync = None
    for fmt in ("%m/%d/%Y %I:%M:%S %p", "%d/%m/%Y %H:%M:%S"):
        try:
            last_sync = datetime.strptime(sync_value, fmt).astimezone(UTC)
            break
        except ValueError:
            continue
    leap_ok = bool(leap and leap.group(1) == "0")
    synchronized = bool(
        leap_ok and 1 <= stratum <= 15 and source
        and "local cmos" not in source.lower()
        and last_sync is not None
        and current.astimezone(UTC) >= last_sync
    )
    return {
        "synchronized": synchronized,
        "leap_indicator": int(leap.group(1)) if leap else None,
        "stratum": stratum,
        "source": source or None,
        "last_successful_sync_at": last_sync.isoformat() if last_sync else None,
        "poll_interval_seconds": int(poll_match.group(1)) if poll_match else None,
        "root_delay_seconds": float(root_delay_match.group(1)) if root_delay_match else None,
        "root_dispersion_seconds": float(root_dispersion_match.group(1)) if root_dispersion_match else None,
    }
