from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.market_data.base import OHLCV, MarketDataProvider, ProviderCapabilities
from atlas.market_data.router import FuturesOHLCVRouter, OHLCVRouterError

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)


class FakeProvider(MarketDataProvider):
    def __init__(self, name, caps, candles=None, error=None):
        self.name = name
        self._caps = caps
        self._candles = candles or []
        self._error = error
        self.calls = 0

    def capabilities(self):
        return self._caps

    def fetch_ohlcv(self, symbol, timeframe, limit=200):
        self.calls += 1
        if self._error:
            raise self._error
        return self._candles[:limit]


def candle(source="p1", timestamp=None, symbol="BTCUSDT", timeframe="5m"):
    timestamp = timestamp or NOW - timedelta(seconds=20)
    return OHLCV(
        timestamp,
        Decimal("100"),
        Decimal("105"),
        Decimal("99"),
        Decimal("102"),
        Decimal("10"),
        symbol,
        timeframe,
        source,
    )


@pytest.fixture
def clock():
    return lambda: NOW


def test_skips_spot_provider(clock):
    spot = FakeProvider("spot", ProviderCapabilities(spot_ohlcv=True), [candle("spot")])
    linear = FakeProvider("p1", ProviderCapabilities(futures_ohlcv=True), [candle()])
    out = FuturesOHLCVRouter([spot, linear], clock=clock).fetch_futures_ohlcv("BTCUSDT", "5m", 10)
    assert out.provider == "p1" and spot.calls == 0 and linear.calls == 1


def test_failover_after_provider_error(clock):
    bad = FakeProvider(
        "p1", ProviderCapabilities(futures_ohlcv=True), error=RuntimeError("blocked")
    )
    good = FakeProvider("p2", ProviderCapabilities(futures_ohlcv=True), [candle("p2")])
    assert (
        FuturesOHLCVRouter([bad, good], clock=clock).fetch_futures_ohlcv("BTCUSDT", "5m").provider
        == "p2"
    )


def test_stale_fails_closed(clock):
    p = FakeProvider(
        "p1",
        ProviderCapabilities(futures_ohlcv=True),
        [candle(timestamp=NOW - timedelta(seconds=300))],
    )
    with pytest.raises(OHLCVRouterError, match="stale"):
        FuturesOHLCVRouter([p], max_age_seconds=60, clock=clock).fetch_futures_ohlcv(
            "BTCUSDT", "5m"
        )


def test_symbol_mismatch_rejected(clock):
    p = FakeProvider("p1", ProviderCapabilities(futures_ohlcv=True), [candle(symbol="ETHUSDT")])
    with pytest.raises(OHLCVRouterError, match="mismatched symbol"):
        FuturesOHLCVRouter([p], clock=clock).fetch_futures_ohlcv("BTCUSDT", "5m")


def test_provider_source_mismatch_rejected(clock):
    p = FakeProvider("p1", ProviderCapabilities(futures_ohlcv=True), [candle("other")])
    with pytest.raises(OHLCVRouterError, match="source/provider mismatch"):
        FuturesOHLCVRouter([p], clock=clock).fetch_futures_ohlcv("BTCUSDT", "5m")


def test_future_timestamp_rejected(clock):
    p = FakeProvider(
        "p1",
        ProviderCapabilities(futures_ohlcv=True),
        [candle(timestamp=NOW + timedelta(minutes=2))],
    )
    with pytest.raises(OHLCVRouterError, match="future-dated"):
        FuturesOHLCVRouter([p], clock=clock).fetch_futures_ohlcv("BTCUSDT", "5m")


def test_duplicate_timestamps_rejected(clock):
    p = FakeProvider("p1", ProviderCapabilities(futures_ohlcv=True), [candle(), candle()])
    with pytest.raises(OHLCVRouterError, match="duplicate"):
        FuturesOHLCVRouter([p], clock=clock).fetch_futures_ohlcv("BTCUSDT", "5m")


def test_constructor_validation():
    p = FakeProvider("p1", ProviderCapabilities(futures_ohlcv=True), [candle()])
    with pytest.raises(ValueError, match="unique"):
        FuturesOHLCVRouter([p, p])
    with pytest.raises(ValueError, match="positive"):
        FuturesOHLCVRouter([p], max_age_seconds=0)
