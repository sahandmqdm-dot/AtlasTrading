"""Fail-closed quality checks for Futures reference prices."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from math import isfinite


@dataclass(frozen=True, slots=True)
class PriceQualityReport:
    valid: bool
    errors: tuple[str, ...]
    age_seconds: float | None = None


def validate_mark_price(
    *,
    mark_price: Decimal | None,
    source_timestamp: datetime | None,
    received_timestamp: datetime | None,
    symbol: str,
    expected_symbol: str,
    now: datetime | None = None,
    max_age_seconds: float = 5.0,
    max_future_skew_seconds: float = 2.0,
) -> PriceQualityReport:
    """Validate a Futures mark price before risk sizing; never silently substitute last price."""
    errors: list[str] = []
    clock = now or datetime.now(timezone.utc)
    timestamps = (("now", clock), ("source_timestamp", source_timestamp),
                  ("received_timestamp", received_timestamp))
    for name, value in timestamps:
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            errors.append(f"{name} must be timezone-aware")
    if errors:
        return PriceQualityReport(False, tuple(errors))
    if not isinstance(mark_price, Decimal) or not mark_price.is_finite() or mark_price <= 0:
        errors.append("mark_price must be a finite positive Decimal")
    if not isinstance(symbol, str) or not symbol.strip() or symbol != expected_symbol:
        errors.append("mark price symbol mismatch")
    if (not isfinite(max_age_seconds) or not isfinite(max_future_skew_seconds)
            or max_age_seconds < 0 or max_future_skew_seconds < 0):
        errors.append("age and future-skew limits must be finite and nonnegative")
    source_utc = source_timestamp.astimezone(timezone.utc)
    received_utc = received_timestamp.astimezone(timezone.utc)
    now_utc = clock.astimezone(timezone.utc)
    age = (now_utc - source_utc).total_seconds()
    receive_age = (now_utc - received_utc).total_seconds()
    if age < -max_future_skew_seconds:
        errors.append("mark price source timestamp is in the future")
    if age > max_age_seconds:
        errors.append("mark price is stale")
    if receive_age < -max_future_skew_seconds:
        errors.append("received timestamp is in the future")
    if received_utc < source_utc:
        errors.append("received timestamp precedes source timestamp")
    return PriceQualityReport(not errors, tuple(errors), age)
