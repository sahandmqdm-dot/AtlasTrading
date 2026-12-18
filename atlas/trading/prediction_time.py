"""Time-aware evaluation primitives for immutable trading predictions.

This module evaluates realized target timing; it does not claim to forecast time
until a separately validated empirical estimator is available.
"""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime
from math import isfinite

@dataclass(frozen=True, slots=True)
class TargetTimingEvaluation:
    status: str
    elapsed_seconds: float | None
    expected_midpoint_seconds: float
    signed_error_seconds: float | None
    absolute_error_seconds: float | None
    within_expiry: bool

def _validate_timestamp(value: datetime, name: str) -> None:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be a timezone-aware datetime")

def _validate_seconds(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite non-negative number")
    result = float(value)
    if not isfinite(result) or result < 0:
        raise ValueError(f"{name} must be a finite non-negative number")
    return result

def evaluate_target_timing(*, issued_at: datetime, observed_at: datetime, hit_at: datetime | None, expected_min_seconds: float, expected_max_seconds: float, expiry_seconds: float) -> TargetTimingEvaluation:
    """Score one target's realized timing; expected windows are external model outputs."""
    _validate_timestamp(issued_at, "issued_at")
    _validate_timestamp(observed_at, "observed_at")
    if hit_at is not None:
        _validate_timestamp(hit_at, "hit_at")
    if observed_at < issued_at:
        raise ValueError("observed_at cannot precede issued_at")
    lower = _validate_seconds(expected_min_seconds, "expected_min_seconds")
    upper = _validate_seconds(expected_max_seconds, "expected_max_seconds")
    expiry = _validate_seconds(expiry_seconds, "expiry_seconds")
    if lower > upper:
        raise ValueError("expected_min_seconds cannot exceed expected_max_seconds")
    if expiry < upper:
        raise ValueError("expiry_seconds cannot be earlier than expected_max_seconds")
    midpoint = (lower + upper) / 2.0
    expiry_at = issued_at.timestamp() + expiry
    if hit_at is None:
        status = "EXPIRED" if observed_at.timestamp() >= expiry_at else "PENDING"
        return TargetTimingEvaluation(status, None, midpoint, None, None, False)
    if hit_at < issued_at:
        raise ValueError("hit_at cannot precede issued_at")
    if hit_at > observed_at:
        raise ValueError("hit_at cannot be later than observed_at")
    elapsed = (hit_at - issued_at).total_seconds()
    within_expiry = hit_at.timestamp() <= expiry_at
    if not within_expiry:
        status = "AFTER_EXPIRY"
    elif elapsed < lower:
        status = "EARLY"
    elif elapsed <= upper:
        status = "ON_TIME"
    else:
        status = "LATE"
    error = elapsed - midpoint
    return TargetTimingEvaluation(status, elapsed, midpoint, error, abs(error), within_expiry)
