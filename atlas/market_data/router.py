"""Fail-closed OHLCV failover router for futures providers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from atlas.market_data.base import OHLCV, MarketDataProvider


@dataclass(frozen=True, slots=True)
class OHLCVRouteResult:
    provider: str
    candles: tuple[OHLCV, ...]
    checked_at: datetime
    last_candle_at: datetime


class OHLCVRouterError(RuntimeError):
    """Raised when no eligible provider can return a valid OHLCV batch."""


class FuturesOHLCVRouter:
    """Selects one futures OHLCV source; never mixes provider batches."""

    def __init__(
        self,
        providers: tuple[MarketDataProvider, ...] | list[MarketDataProvider],
        *,
        max_age_seconds: int = 120,
        clock: Callable[[], datetime] | None = None,
    ):
        if not providers:
            raise ValueError("At least one provider is required")
        if max_age_seconds <= 0:
            raise ValueError("max_age_seconds must be positive")
        names = [p.name.strip().lower() for p in providers]
        if len(names) != len(set(names)):
            raise ValueError("Provider names must be unique")
        self.providers = tuple(providers)
        self.max_age_seconds = max_age_seconds
        self.clock = clock or (lambda: datetime.now(UTC))

    @staticmethod
    def _utc(dt: datetime) -> datetime:
        if dt.tzinfo is None:
            raise ValueError("Candle timestamp must be timezone-aware")
        return dt.astimezone(UTC)

    def _validate(self, provider, candles, symbol, timeframe, limit, now):
        if not candles or len(candles) > limit:
            raise ValueError("Empty or oversized OHLCV batch")
        sym = symbol.strip().upper().replace("/", "")
        ordered = sorted(candles, key=lambda c: self._utc(c.timestamp))
        seen = set()
        for c in ordered:
            ts = self._utc(c.timestamp)
            if ts > now + timedelta(seconds=5):
                raise ValueError("future-dated candle")
            if ts in seen:
                raise ValueError("duplicate candle timestamp")
            seen.add(ts)
            if c.symbol.strip().upper().replace("/", "") != sym:
                raise ValueError("mismatched symbol")
            if c.timeframe != timeframe:
                raise ValueError("mismatched timeframe")
            if c.source.strip().lower() != provider.name.strip().lower():
                raise ValueError("source/provider mismatch")
            values = (c.open, c.high, c.low, c.close, c.volume)
            if any(not v.is_finite() or v < 0 for v in values):
                raise ValueError("non-finite or negative OHLCV")
            if min(c.open, c.high, c.low, c.close) <= 0:
                raise ValueError("non-positive price")
            if c.high < max(c.open, c.close, c.low) or c.low > min(c.open, c.close, c.high):
                raise ValueError("inconsistent OHLC")
        last = ordered[-1]
        age = (now - self._utc(last.timestamp)).total_seconds()
        if age < -5 or age > self.max_age_seconds:
            raise ValueError(f"stale/future candle age={age:.1f}s")
        return tuple(ordered)

    def fetch_futures_ohlcv(
        self, symbol: str, timeframe: str, limit: int = 200
    ) -> OHLCVRouteResult:
        if not symbol.strip() or not timeframe:
            raise ValueError("symbol and timeframe required")
        if not 1 <= limit <= 1000:
            raise ValueError("limit must be 1..1000")
        now = self._utc(self.clock())
        errors = []
        for provider in self.providers:
            try:
                if not provider.capabilities().futures_ohlcv:
                    errors.append(f"{provider.name}: futures unsupported")
                    continue
                candles = provider.fetch_ohlcv(symbol, timeframe, limit)
                valid = self._validate(provider, candles, symbol, timeframe, limit, now)
                return OHLCVRouteResult(provider.name, valid, now, self._utc(valid[-1].timestamp))
            except Exception as exc:
                errors.append(f"{provider.name}: {type(exc).__name__}: {exc}")
        raise OHLCVRouterError("No valid futures OHLCV provider: " + " | ".join(errors))
