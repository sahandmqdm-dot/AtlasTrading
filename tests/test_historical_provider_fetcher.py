from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from atlas.market_data.base import OHLCV, MarketDataProvider, ProviderCapabilities
from atlas.market_data.historical import HistoricalRangeUnavailable, ProviderHistoryFetcher


class FakeProvider(MarketDataProvider):
    name = "fake"

    def __init__(self, bars):
        self.bars = bars
        self.requested_limit = None

    def capabilities(self):
        return ProviderCapabilities(futures_ohlcv=True)

    def fetch_ohlcv(self, symbol, timeframe, limit=200):
        self.requested_limit = limit
        return self.bars[-limit:]


def _bars(count=3):
    start = datetime(2026, 1, 1, 0, 30, tzinfo=UTC)
    return [
        OHLCV(
            timestamp=start + timedelta(minutes=15 * i),
            open=Decimal("100"), high=Decimal("101"), low=Decimal("99"),
            close=Decimal("100"), volume=Decimal("10"),
            symbol="BTC-USDT-SWAP", timeframe="15m", source="fake",
        )
        for i in range(count)
    ]


def test_fetcher_returns_only_exact_inclusive_range_in_order():
    provider = FakeProvider(_bars())
    fetch = ProviderHistoryFetcher(provider, max_candles=20, warmup_candles=2)
    result = fetch(
        symbol="BTC-USDT-SWAP", timeframe="15m",
        start=datetime(2026, 1, 1, 0, 30, tzinfo=UTC),
        end=datetime(2026, 1, 1, 1, 0, tzinfo=UTC),
    )
    assert [bar.timestamp.minute for bar in result] == [30, 45, 0]
    assert provider.requested_limit == 3


def test_fetcher_fails_closed_when_recent_window_cannot_cover_old_range():
    provider = FakeProvider(_bars())
    fetch = ProviderHistoryFetcher(provider, max_candles=20, warmup_candles=2)
    with pytest.raises(HistoricalRangeUnavailable, match="exact bars"):
        fetch(
            symbol="BTC-USDT-SWAP", timeframe="15m",
            start=datetime(2025, 12, 31, 0, 0, tzinfo=UTC),
            end=datetime(2025, 12, 31, 0, 15, tzinfo=UTC),
        )


def test_fetcher_rejects_range_exceeding_configured_bound():
    fetch = ProviderHistoryFetcher(FakeProvider(_bars()), max_candles=5, warmup_candles=2)
    with pytest.raises(HistoricalRangeUnavailable, match="adapter limit"):
        fetch(
            symbol="BTC-USDT-SWAP", timeframe="15m",
            start=datetime(2026, 1, 1, tzinfo=UTC),
            end=datetime(2026, 1, 1, 2, 0, tzinfo=UTC),
        )


def test_fetcher_requires_timezone_aware_bounds():
    fetch = ProviderHistoryFetcher(FakeProvider(_bars()), max_candles=20, warmup_candles=2)
    with pytest.raises(ValueError, match="timezone-aware"):
        fetch(
            symbol="BTC-USDT-SWAP", timeframe="15m",
            start=datetime(2026, 1, 1),
            end=datetime(2026, 1, 1, 0, 15, tzinfo=UTC),
        )


def test_fetcher_rejects_mixed_instrument_or_provider_identity():
    bars = _bars()
    from dataclasses import replace
    bars[0] = replace(bars[0], source="another-provider")
    provider = FakeProvider(bars)
    fetch = ProviderHistoryFetcher(provider, max_candles=20, warmup_candles=2)
    with pytest.raises(HistoricalRangeUnavailable, match="different symbol"):
        fetch(
            symbol="BTC-USDT-SWAP", timeframe="15m",
            start=datetime(2026, 1, 1, 0, 30, tzinfo=UTC),
            end=datetime(2026, 1, 1, 1, 0, tzinfo=UTC),
        )


class NativeRangeProvider(FakeProvider):
    def __init__(self, bars):
        super().__init__(bars)
        self.range_request = None

    def fetch_ohlcv_range(self, symbol, timeframe, start, end):
        self.range_request = (symbol, timeframe, start, end)
        return self.bars


def test_fetcher_prefers_native_exact_range_pagination():
    provider = NativeRangeProvider(_bars())
    fetch = ProviderHistoryFetcher(provider, max_candles=20, warmup_candles=2)
    start = datetime(2026, 1, 1, 0, 30, tzinfo=UTC)
    end = datetime(2026, 1, 1, 1, 0, tzinfo=UTC)
    result = fetch(symbol="BTC-USDT-SWAP", timeframe="15m", start=start, end=end)
    assert len(result) == 3
    assert provider.range_request == ("BTC-USDT-SWAP", "15m", start, end)
    assert provider.requested_limit is None