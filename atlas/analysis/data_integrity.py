"""Strict validation gate for market candle inputs; fail closed before indicators."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from math import isfinite
from typing import Iterable

from atlas.contracts.market_data import CandleContract, detect_gaps


@dataclass(frozen=True, slots=True)
class IntegrityReport:
    valid: bool
    errors: tuple[str, ...]
    warnings: tuple[str, ...]


def _timeframe_seconds(timeframe: str) -> int | None:
    """Convert common timeframe labels to seconds."""
    if len(timeframe) < 2 or not timeframe[:-1].isdigit():
        return None
    count = int(timeframe[:-1])
    units = {"m": 60, "h": 3600, "d": 86400, "w": 604800}
    unit = timeframe[-1].lower()
    if count <= 0 or unit not in units:
        return None
    return count * units[unit]


def _finite_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return False
    try:
        return isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def validate_candles(
    candles: Iterable[object],
    *,
    now: datetime | None = None,
    max_future_seconds: float = 5.0,
    require_monotonic: bool = True,
) -> IntegrityReport:
    """Check timestamps, symbol/timeframe consistency, and OHLCV invariants."""
    rows = list(candles)
    errors: list[str] = []
    warnings: list[str] = []

    if not rows:
        return IntegrityReport(False, ("empty candle set",), ())

    clock = now or datetime.now(timezone.utc)
    if clock.tzinfo is None or clock.utcoffset() is None:
        return IntegrityReport(False, ("now must be timezone-aware",), ())
    if not isfinite(max_future_seconds) or max_future_seconds < 0:
        return IntegrityReport(False, ("max_future_seconds must be finite and nonnegative",), ())

    seen: set[datetime] = set()
    prior: datetime | None = None
    symbols: set[str] = set()
    timeframes: set[str] = set()

    for index, candle in enumerate(rows):
        timestamp = getattr(candle, "timestamp", None)
        if (
            not isinstance(timestamp, datetime)
            or timestamp.tzinfo is None
            or timestamp.utcoffset() is None
        ):
            errors.append(f"row {index}: timestamp must be timezone-aware")
            continue

        timestamp_utc = timestamp.astimezone(timezone.utc)
        if timestamp_utc in seen:
            errors.append(f"row {index}: duplicate timestamp")
        seen.add(timestamp_utc)

        if require_monotonic and prior is not None and timestamp_utc <= prior:
            errors.append(f"row {index}: timestamps are not strictly increasing")
        prior = timestamp_utc

        if (timestamp_utc - clock.astimezone(timezone.utc)).total_seconds() > max_future_seconds:
            errors.append(f"row {index}: timestamp is in the future")

        fields = {name: getattr(candle, name, None) for name in ("open", "high", "low", "close", "volume")}
        invalid_numeric = False
        for name, value in fields.items():
            if not _finite_number(value):
                errors.append(f"row {index}: {name} must be finite numeric")
                invalid_numeric = True

        if not invalid_numeric:
            open_price, high, low, close, volume = (
                float(fields[name])
                for name in ("open", "high", "low", "close", "volume")
            )
            if min(open_price, high, low, close) <= 0:
                errors.append(f"row {index}: OHLC must be positive")
            if high < max(open_price, close, low):
                errors.append(f"row {index}: high violates OHLC bounds")
            if low > min(open_price, close, high):
                errors.append(f"row {index}: low violates OHLC bounds")
            if volume < 0:
                errors.append(f"row {index}: volume cannot be negative")


        if not invalid_numeric:
            try:
                CandleContract(
                    timestamp=timestamp,
                    symbol=getattr(candle, "symbol", ""),
                    timeframe=getattr(candle, "timeframe", ""),
                    source=getattr(candle, "source", ""),
                    open=Decimal(str(fields["open"])),
                    high=Decimal(str(fields["high"])),
                    low=Decimal(str(fields["low"])),
                    close=Decimal(str(fields["close"])),
                    volume=Decimal(str(fields["volume"])),
                )
            except (ValueError, TypeError, ArithmeticError) as exc:
                errors.append(f"row {index}: contract validation failed: {exc}")

        for name, collection in (("symbol", symbols), ("timeframe", timeframes)):
            value = getattr(candle, name, None)
            if not isinstance(value, str) or not value.strip():
                errors.append(f"row {index}: {name} missing")
            else:
                collection.add(value)

    if len(symbols) > 1:
        errors.append("mixed symbols")
    if len(timeframes) > 1:
        errors.append("mixed timeframes")

    if not errors and len(timeframes) == 1:
        timeframe = next(iter(timeframes))
        seconds = _timeframe_seconds(timeframe)
        if seconds is None:
            warnings.append(f"gap detection skipped: unsupported timeframe {timeframe}")
        else:
            gap_report = detect_gaps(
                [getattr(row, "timestamp") for row in rows],
                interval=timedelta(seconds=seconds),
            )
            for previous, current, missing in gap_report.gaps:
                warnings.append(
                    f"gap detected between {previous.isoformat()} and {current.isoformat()}: "
                    f"{missing.total_seconds():g}s missing"
                )

    return IntegrityReport(not errors, tuple(errors), tuple(warnings))
