from datetime import UTC, datetime, timedelta
import pytest
from atlas.market_data.bybit import BybitMarketDataError, BybitMarketDataProvider

def _row(stamp):
    return [str(int(stamp.timestamp() * 1000)), "100", "102", "99", "101", "12", "1200"]

def test_bybit_range_fetch_paginates_backwards_and_returns_chronological(monkeypatch):
    provider = BybitMarketDataProvider(market_type="linear")
    start = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    stamps = [start + timedelta(minutes=15 * i) for i in range(3)]
    requests = []
    def fake_get(path, params):
        requests.append(params.copy())
        rows = [_row(stamps[2]), _row(stamps[1])] if len(requests) == 1 else [_row(stamps[0])]
        return {"retCode": 0, "result": {"list": rows}}
    monkeypatch.setattr(provider, "_get_json", fake_get)
    result = provider.fetch_ohlcv_range("BTCUSDT", "15m", stamps[0], stamps[2], max_pages=3)
    assert [bar.timestamp for bar in result] == stamps
    assert requests[1]["end"] == str(int(stamps[1].timestamp() * 1000) - 1)

def test_bybit_range_fetch_rejects_missing_candle(monkeypatch):
    provider = BybitMarketDataProvider(market_type="linear")
    start = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    def fake_get(path, params):
        return {"retCode": 0, "result": {"list": [_row(start), _row(start + timedelta(minutes=30))]}}
    monkeypatch.setattr(provider, "_get_json", fake_get)
    with pytest.raises(BybitMarketDataError, match="incomplete"):
        provider.fetch_ohlcv_range("BTCUSDT", "15m", start, start + timedelta(minutes=30))

def test_bybit_range_fetch_rejects_unaligned_and_naive_bounds():
    provider = BybitMarketDataProvider(market_type="linear")
    end = datetime(2026, 1, 1, 0, 16, tzinfo=UTC)
    with pytest.raises(ValueError, match="align"):
        provider.fetch_ohlcv_range("BTCUSDT", "15m", datetime(2026, 1, 1, 0, 1, tzinfo=UTC), end)
    with pytest.raises(ValueError, match="timezone-aware"):
        provider.fetch_ohlcv_range("BTCUSDT", "15m", datetime(2026, 1, 1), end)


def test_bybit_range_fetch_rejects_weekly_epoch_ambiguity():
    provider = BybitMarketDataProvider(market_type="linear")
    start = datetime(2026, 1, 5, tzinfo=UTC)
    with pytest.raises(ValueError, match="daily timeframes"):
        provider.fetch_ohlcv_range("BTCUSDT", "1w", start, start + timedelta(days=7))
