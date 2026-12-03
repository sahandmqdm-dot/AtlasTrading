"""Canonical core market-data contracts and time-gap detection."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal



@dataclass(frozen=True, slots=True)
class CandleContract:
    timestamp: datetime
    symbol: str
    timeframe: str
    source: str
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal

    def __post_init__(self) -> None:
        if self.timestamp.tzinfo is None or self.timestamp.utcoffset() is None:
            raise ValueError("timestamp must be timezone-aware")
        for name in ("symbol", "timeframe", "source"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be a non-empty string")
        for name in ("open", "high", "low", "close", "volume"):
            value = getattr(self, name)
            if not isinstance(value, Decimal) or not value.is_finite():
                raise ValueError(f"{name} must be a finite Decimal")
        if min(self.open, self.high, self.low, self.close) <= 0:
            raise ValueError("OHLC prices must be positive")
        if self.high < max(self.open, self.low, self.close):
            raise ValueError("high violates OHLC bounds")
        if self.low > min(self.open, self.high, self.close):
            raise ValueError("low violates OHLC bounds")
        if self.volume < 0:
            raise ValueError("volume cannot be negative")


@dataclass(frozen=True, slots=True)
class GapReport:
    expected_interval: timedelta
    gaps: tuple[tuple[datetime, datetime, timedelta], ...]

    @property
    def has_gaps(self) -> bool:
        return bool(self.gaps)


def detect_gaps(timestamps: list[datetime], *, interval: timedelta) -> GapReport:
    """Identify missing intervals between ordered timestamps; does not reject the series."""
    if interval <= timedelta(0):
        raise ValueError("interval must be positive")
    if not timestamps:
        return GapReport(interval, ())
    normalized: list[datetime] = []
    for stamp in timestamps:
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError("timestamps must be timezone-aware")
        normalized.append(stamp.astimezone(timezone.utc))
    if any(b <= a for a, b in zip(normalized, normalized[1:])):
        raise ValueError("timestamps must be strictly increasing")
    found = []
    for previous, current in zip(normalized, normalized[1:]):
        elapsed = current - previous
        if elapsed > interval:
            missing = elapsed - interval
            found.append((previous, current, missing))
    return GapReport(interval, tuple(found))
