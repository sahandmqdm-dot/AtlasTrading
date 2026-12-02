"""Bounded historical-range adapter for existing read-only market providers.

Current provider contracts expose recent OHLCV windows, not arbitrary start/end
pagination. This adapter makes that limitation explicit: it filters exact UTC
candle-open timestamps and never fabricates or substitutes bars.
"""
from __future__ import annotations

from datetime import datetime, timezone

from atlas.market_data.base import MarketDataProvider, OHLCV


def _timeframe_interval(timeframe: str):
    if not isinstance(timeframe, str) or len(timeframe) < 2 or not timeframe[:-1].isdigit():
        raise ValueError("unsupported timeframe")
    count = int(timeframe[:-1])
    seconds = {"m": 60, "h": 3600, "d": 86400, "w": 604800}.get(timeframe[-1].lower())
    if count <= 0 or seconds is None:
        raise ValueError("unsupported timeframe")
    from datetime import timedelta
    return timedelta(seconds=count * seconds)


class HistoricalRangeUnavailable(RuntimeError):
    """The provider's bounded recent window cannot cover the requested range."""


class ProviderHistoryFetcher:
    """Adapt a read-only provider's recent OHLCV endpoint to an exact bounded range."""

    def __init__(
        self,
        provider: MarketDataProvider,
        *,
        max_candles: int = 1000,
        warmup_candles: int = 200,
    ) -> None:
        if isinstance(max_candles, bool) or not isinstance(max_candles, int) or max_candles < 2:
            raise ValueError("max_candles must be an integer >= 2")
        if (
            isinstance(warmup_candles, bool)
            or not isinstance(warmup_candles, int)
            or warmup_candles < 1
        ):
            raise ValueError("warmup_candles must be a positive integer")
        if warmup_candles > max_candles:
            raise ValueError("warmup_candles cannot exceed max_candles")
        self._provider = provider
        self._max_candles = max_candles
        self._warmup_candles = warmup_candles

    def __call__(
        self,
        *,
        symbol: str,
        timeframe: str,
        start: datetime,
        end: datetime,
    ) -> list[OHLCV]:
        if start.tzinfo is None or start.utcoffset() is None:
            raise ValueError("start must be timezone-aware")
        if end.tzinfo is None or end.utcoffset() is None:
            raise ValueError("end must be timezone-aware")
        start_utc = start.astimezone(timezone.utc)
        end_utc = end.astimezone(timezone.utc)
        if end_utc < start_utc:
            raise ValueError("end must not precede start")

        interval = _timeframe_interval(timeframe)
        span = int((end_utc - start_utc) / interval) + 1
        requested = max(self._warmup_candles, span)
        if requested > self._max_candles:
            raise HistoricalRangeUnavailable(
                f"requested range needs {requested} bars; adapter limit is {self._max_candles}"
            )

        # Prefer an exchange-native exact-range endpoint when available.
        # Otherwise retain the deliberately bounded recent-window fallback.
        range_fetcher = getattr(self._provider, "fetch_ohlcv_range", None)
        if callable(range_fetcher):
            bars = range_fetcher(symbol, timeframe, start_utc, end_utc)
        else:
            bars = self._provider.fetch_ohlcv(symbol, timeframe, limit=requested)
        selected: list[OHLCV] = []
        for bar in bars:
            if (
                bar.symbol != symbol
                or bar.timeframe != timeframe
                or bar.source != self._provider.name
            ):
                raise HistoricalRangeUnavailable(
                    "provider returned a candle for a different symbol, timeframe, or source"
                )
            if bar.timestamp.tzinfo is None or bar.timestamp.utcoffset() is None:
                raise HistoricalRangeUnavailable("provider returned a naive candle timestamp")
            stamp = bar.timestamp.astimezone(timezone.utc)
            if start_utc <= stamp <= end_utc:
                selected.append(bar)
        selected.sort(key=lambda item: item.timestamp.astimezone(timezone.utc))

        expected_count = span
        if len(selected) != expected_count:
            raise HistoricalRangeUnavailable(
                f"requested {expected_count} exact bars but provider window contained "
                f"{len(selected)}; arbitrary historical pagination is not supported"
            )
        return selected
