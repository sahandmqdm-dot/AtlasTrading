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
    timestamp = timestamp or NOW - timedelta(seconds=320)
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
        [candle(timestamp=NOW - timedelta(seconds=900))],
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


def test_okx_swap_symbol_alias_is_normalized_to_requested_usdt_symbol(clock):
    okx_candle = candle(source="okx", symbol="BTC-USDT-SWAP")
    provider = FakeProvider("okx", ProviderCapabilities(futures_ohlcv=True), [okx_candle])
    result = FuturesOHLCVRouter([provider], clock=clock).fetch_futures_ohlcv("BTCUSDT", "5m")
    assert result.provider == "okx"
    assert result.candles[0].symbol == "BTC-USDT-SWAP"


def test_router_drops_trailing_incomplete_candle(clock):
    completed = candle(timestamp=NOW - timedelta(seconds=320))
    forming = candle(timestamp=NOW - timedelta(seconds=60))
    provider = FakeProvider("p1", ProviderCapabilities(futures_ohlcv=True), [completed, forming])
    result = FuturesOHLCVRouter([provider], clock=clock).fetch_futures_ohlcv("BTCUSDT", "5m")
    assert len(result.candles) == 1
    assert result.candles[0].timestamp == completed.timestamp


def test_router_rejects_batch_with_only_incomplete_candles(clock):
    forming = candle(timestamp=NOW - timedelta(seconds=60))
    provider = FakeProvider("p1", ProviderCapabilities(futures_ohlcv=True), [forming])
    with pytest.raises(OHLCVRouterError, match="no completed candles"):
        FuturesOHLCVRouter([provider], clock=clock).fetch_futures_ohlcv("BTCUSDT", "5m")


def _timeframe_candles(provider_name, timeframe, count=60):
    interval = {"15m": 900, "1h": 3600, "4h": 14400}[timeframe]
    latest_open = NOW - timedelta(seconds=interval + 10)
    return [
        candle(
            source=provider_name,
            timeframe=timeframe,
            timestamp=latest_open - timedelta(seconds=interval * (count - 1 - index)),
        )
        for index in range(count)
    ]


class MultiTimeframeFakeProvider(MarketDataProvider):
    def __init__(self, name, fail_timeframe=None):
        self.name = name
        self.fail_timeframe = fail_timeframe
        self.calls = []

    def capabilities(self):
        return ProviderCapabilities(futures_ohlcv=True)

    def fetch_ohlcv(self, symbol, timeframe, limit=200):
        self.calls.append(timeframe)
        if timeframe == self.fail_timeframe:
            raise RuntimeError(f"{timeframe} endpoint unavailable")
        return _timeframe_candles(self.name, timeframe)[:limit]


def test_multi_timeframe_router_uses_one_provider_for_complete_bundle(clock):
    provider = MultiTimeframeFakeProvider("p1")
    result = FuturesOHLCVRouter([provider], clock=clock).fetch_multi_timeframe(
        "BTCUSDT", ("15m", "1h", "4h"), 100, min_candles=55
    )
    assert result.provider == "p1"
    assert result.market_snapshot_id and len(result.market_snapshot_id) == 24
    assert set(result.by_timeframe()) == {"15m", "1h", "4h"}
    assert provider.calls == ["15m", "1h", "4h"]
    assert {c.source for rows in result.by_timeframe().values() for c in rows} == {"p1"}


def test_multi_timeframe_router_fails_over_entire_bundle_not_one_timeframe(clock):
    partial = MultiTimeframeFakeProvider("p1", fail_timeframe="4h")
    complete = MultiTimeframeFakeProvider("p2")
    result = FuturesOHLCVRouter([partial, complete], clock=clock).fetch_multi_timeframe(
        "BTCUSDT", ("15m", "1h", "4h"), 100, min_candles=55
    )
    assert result.provider == "p2"
    assert partial.calls == ["15m", "1h", "4h"]
    assert complete.calls == ["15m", "1h", "4h"]
    assert all(c.source == "p2" for rows in result.by_timeframe().values() for c in rows)
    assert any("p1" in attempt and "4h endpoint unavailable" in attempt for attempt in result.attempts)


def test_multi_timeframe_router_rejects_insufficient_bundle_and_fails_over(clock):
    class ShortProvider(MultiTimeframeFakeProvider):
        def fetch_ohlcv(self, symbol, timeframe, limit=200):
            self.calls.append(timeframe)
            return _timeframe_candles(self.name, timeframe, count=10)

    short = ShortProvider("p1")
    complete = MultiTimeframeFakeProvider("p2")
    result = FuturesOHLCVRouter([short, complete], clock=clock).fetch_multi_timeframe(
        "BTCUSDT", ("15m", "1h", "4h"), 100, min_candles=55
    )
    assert result.provider == "p2"
    assert all(len(rows) >= 55 for rows in result.by_timeframe().values())
    assert any("insufficient completed candles" in attempt for attempt in result.attempts)


def test_multi_timeframe_router_rejects_excessive_fetch_time_skew():
    class AdvancingClock:
        def __init__(self):
            self.calls = 0

        def __call__(self):
            self.calls += 1
            return NOW + timedelta(seconds=(self.calls - 1) * 10)

    provider = MultiTimeframeFakeProvider("p1")
    with pytest.raises(OHLCVRouterError, match="observation skew"):
        FuturesOHLCVRouter([provider], clock=AdvancingClock()).fetch_multi_timeframe(
            "BTCUSDT", ("15m", "1h", "4h"), 100, min_candles=55,
            max_observation_skew_seconds=15,
        )


def test_router_rejects_missing_candle_intervals(clock):
    first = candle(timestamp=NOW - timedelta(seconds=920))
    second = candle(timestamp=NOW - timedelta(seconds=320))
    provider = FakeProvider("p1", ProviderCapabilities(futures_ohlcv=True), [first, second])
    with pytest.raises(OHLCVRouterError, match="missing candle interval"):
        FuturesOHLCVRouter([provider], clock=clock).fetch_futures_ohlcv("BTCUSDT", "5m", 10)


def test_insufficient_completed_candles_triggers_provider_failover(clock):
    short = FakeProvider(
        "p1", ProviderCapabilities(futures_ohlcv=True),
        [candle(timestamp=NOW - timedelta(seconds=320))],
    )
    complete = FakeProvider(
        "p2", ProviderCapabilities(futures_ohlcv=True),
        [
            candle(source="p2", timestamp=NOW - timedelta(seconds=620)),
            candle(source="p2", timestamp=NOW - timedelta(seconds=320)),
        ],
    )
    result = FuturesOHLCVRouter([short, complete], clock=clock).fetch_futures_ohlcv(
        "BTCUSDT", "5m", 10, min_candles=2
    )
    assert result.provider == "p2"
    assert len(result.candles) == 2
    assert any("insufficient completed candles" in item for item in result.attempts)


def test_minimum_candle_requirement_is_validated():
    p = FakeProvider("p1", ProviderCapabilities(futures_ohlcv=True), [candle()])
    with pytest.raises(ValueError, match="min_candles"):
        FuturesOHLCVRouter([p]).fetch_futures_ohlcv("BTCUSDT", "5m", 10, min_candles=11)
