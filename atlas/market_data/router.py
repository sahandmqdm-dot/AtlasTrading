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
    attempts: tuple[str, ...] = ()


class OHLCVRouterError(RuntimeError):
    """Raised when no eligible provider can return a valid OHLCV batch."""


@dataclass(frozen=True, slots=True)
class MultiTimeframeOHLCVRouteResult:
    provider: str
    symbol: str
    candles_by_timeframe: tuple[tuple[str, tuple[OHLCV, ...]], ...]
    checked_at: datetime
    market_snapshot_id: str
    timeframe_received_at: tuple[tuple[str, datetime], ...]
    observation_skew_seconds: float
    attempts: tuple[str, ...] = ()

    def by_timeframe(self) -> dict[str, tuple[OHLCV, ...]]:
        return dict(self.candles_by_timeframe)

    def received_at_by_timeframe(self) -> dict[str, datetime]:
        return dict(self.timeframe_received_at)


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
        def canonical(value: str) -> str:
            return value.strip().upper().replace("/", "").replace("-", "").removesuffix("SWAP")
        sym = canonical(symbol)
        ordered = sorted(candles, key=lambda c: self._utc(c.timestamp))
        seen = set()
        for c in ordered:
            ts = self._utc(c.timestamp)
            if ts > now + timedelta(seconds=5):
                raise ValueError("future-dated candle")
            if ts in seen:
                raise ValueError("duplicate candle timestamp")
            seen.add(ts)
            if canonical(c.symbol) != sym:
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
        import re
        interval_match = re.fullmatch(r"([1-9][0-9]*)(m|h|d|w)", timeframe.strip().lower())
        interval_seconds = (
            int(interval_match.group(1)) * {"m": 60, "h": 3600, "d": 86400, "w": 604800}[interval_match.group(2)]
            if interval_match else 0
        )
        # Provider timestamps are candle OPEN times. Drop only the trailing
        # still-forming bar; never let an unfinished candle enter analysis.
        if interval_seconds:
            # Missing bars are not interpolated: a gap invalidates this batch so
            # the router can try another complete provider rather than hiding it.
            for previous, current in zip(ordered, ordered[1:]):
                delta = (self._utc(current.timestamp) - self._utc(previous.timestamp)).total_seconds()
                if delta > interval_seconds * 1.5:
                    raise ValueError(f"missing candle interval: gap={delta:.1f}s expected={interval_seconds}s")
                if delta < interval_seconds * 0.5:
                    raise ValueError(f"misaligned candle interval: gap={delta:.1f}s expected={interval_seconds}s")
            incomplete = [
                index for index, candle in enumerate(ordered)
                if self._utc(candle.timestamp) + timedelta(seconds=interval_seconds) > now + timedelta(seconds=5)
            ]
            if any(index != len(ordered) - 1 for index in incomplete):
                raise ValueError("non-final candle appears before latest candle")
            if incomplete:
                ordered = ordered[:-1]
            if not ordered:
                raise ValueError("no completed candles available")
        last = ordered[-1]
        # Freshness is measured from expected close, not the candle-open time.
        close_at = self._utc(last.timestamp) + timedelta(seconds=interval_seconds)
        age = (now - close_at).total_seconds()
        max_allowed_age = max(self.max_age_seconds, interval_seconds * 1.5)
        if age < -5 or age > max_allowed_age:
            raise ValueError(f"stale/future candle age={age:.1f}s")
        return tuple(ordered)

    def fetch_futures_ohlcv(
        self, symbol: str, timeframe: str, limit: int = 200, *, min_candles: int = 1
    ) -> OHLCVRouteResult:
        if not symbol.strip() or not timeframe:
            raise ValueError("symbol and timeframe required")
        if not 1 <= limit <= 1000:
            raise ValueError("limit must be 1..1000")
        if not 1 <= min_candles <= limit:
            raise ValueError("min_candles must be between 1 and limit")
        now = self._utc(self.clock())
        errors = []
        for provider in self.providers:
            try:
                if not provider.capabilities().futures_ohlcv:
                    errors.append(f"{provider.name}: futures unsupported")
                    continue
                candles = provider.fetch_ohlcv(symbol, timeframe, limit)
                valid = self._validate(provider, candles, symbol, timeframe, limit, now)
                if len(valid) < min_candles:
                    raise ValueError(
                        f"insufficient completed candles ({len(valid)} < {min_candles})"
                    )
                return OHLCVRouteResult(provider.name, valid, now, self._utc(valid[-1].timestamp), tuple(errors))
            except Exception as exc:
                errors.append(f"{provider.name}: {type(exc).__name__}: {exc}")
        raise OHLCVRouterError("No valid futures OHLCV provider: " + " | ".join(errors))

    def fetch_multi_timeframe(
        self,
        symbol: str,
        timeframes: tuple[str, ...] | list[str],
        limit: int = 100,
        *,
        min_candles: int = 1,
        max_observation_skew_seconds: float = 15.0,
    ) -> MultiTimeframeOHLCVRouteResult:
        """Fetch a complete timeframe bundle from one provider or fail over as a unit.

        A provider is selected only if it returns valid, sufficiently populated
        completed-candle batches for every requested timeframe. Partial bundles
        are discarded; data from different exchanges is never combined.
        """
        import hashlib

        requested = tuple(str(tf).strip() for tf in timeframes)
        if not symbol.strip() or not requested:
            raise ValueError("symbol and at least one timeframe are required")
        if len(set(requested)) != len(requested) or any(not tf for tf in requested):
            raise ValueError("timeframes must be non-empty and unique")
        if not 1 <= limit <= 1000 or not 1 <= min_candles <= limit:
            raise ValueError("invalid limit/min_candles")
        if not 0 <= max_observation_skew_seconds <= 300:
            raise ValueError("max observation skew must be between 0 and 300 seconds")
        now = self._utc(self.clock())
        errors: list[str] = []
        for provider in self.providers:
            try:
                if not provider.capabilities().futures_ohlcv:
                    errors.append(f"{provider.name}: futures unsupported")
                    continue
                bundle: list[tuple[str, tuple[OHLCV, ...]]] = []
                observations: list[tuple[str, datetime]] = []
                for timeframe in requested:
                    rows = provider.fetch_ohlcv(symbol, timeframe, limit)
                    valid = self._validate(provider, rows, symbol, timeframe, limit, now)
                    if len(valid) < min_candles:
                        raise ValueError(
                            f"{timeframe}: insufficient completed candles "
                            f"({len(valid)} < {min_candles})"
                        )
                    bundle.append((timeframe, valid))
                    observations.append((timeframe, self._utc(self.clock())))
                observation_times = [observed for _, observed in observations]
                skew = (max(observation_times) - min(observation_times)).total_seconds()
                if skew > max_observation_skew_seconds:
                    raise ValueError(
                        f"observation skew {skew:.1f}s exceeds "
                        f"{max_observation_skew_seconds:.1f}s"
                    )
                received_at = max(observation_times)
                canonical = "|".join(
                    f"{provider.name.lower()}:{symbol.upper()}:{tf}:"
                    f"{candles[-1].timestamp.astimezone(UTC).isoformat()}:{len(candles)}"
                    for tf, candles in bundle
                )
                snapshot_id = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]
                return MultiTimeframeOHLCVRouteResult(
                    provider=provider.name,
                    symbol=symbol.upper(),
                    candles_by_timeframe=tuple(bundle),
                    checked_at=received_at,
                    market_snapshot_id=snapshot_id,
                    timeframe_received_at=tuple(observations),
                    observation_skew_seconds=round(skew, 3),
                    attempts=tuple(errors),
                )
            except Exception as exc:
                errors.append(f"{provider.name}: {type(exc).__name__}: {exc}")
        raise OHLCVRouterError(
            "No single provider returned a coherent multi-timeframe bundle: "
            + " | ".join(errors)
        )
