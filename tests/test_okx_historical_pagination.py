from datetime import UTC, datetime, timedelta
import pytest
from atlas.market_data.okx import OKXMarketDataError, OKXMarketDataProvider

def _row(stamp, confirm="1"):
    return [str(int(stamp.timestamp() * 1000)), "100", "102", "99", "101", "12", "12", "1200", confirm]

def test_okx_history_paginates_with_exclusive_after_cursor(monkeypatch):
    provider = OKXMarketDataProvider()
    start = datetime(2026, 1, 1, tzinfo=UTC)
    stamps = [start + timedelta(minutes=15 * i) for i in range(3)]
    calls = []
    def fake_get(path, params):
        calls.append((path, params.copy()))
        rows = [_row(stamps[2]), _row(stamps[1])] if len(calls) == 1 else [_row(stamps[0])]
        return {"code": "0", "data": rows}
    monkeypatch.setattr(provider, "_get_json", fake_get)
    monkeypatch.setattr("time.sleep", lambda _: None)
    result = provider.fetch_ohlcv_range("BTCUSDT", "15m", stamps[0], stamps[2], max_pages=3)
    assert [bar.timestamp for bar in result] == stamps
    assert calls[0][0] == "/api/v5/market/history-candles"
    assert calls[0][1]["after"] == str(int(stamps[2].timestamp() * 1000) + 1)
    assert calls[1][1]["after"] == str(int(stamps[1].timestamp() * 1000))
    assert all(bar.symbol == "BTCUSDT" and bar.source == "okx" for bar in result)

def test_okx_history_rejects_missing_confirmed_candle(monkeypatch):
    provider = OKXMarketDataProvider()
    start = datetime(2026, 1, 1, tzinfo=UTC)
    def fake_get(path, params):
        return {"code": "0", "data": [_row(start), _row(start + timedelta(minutes=30))]}
    monkeypatch.setattr(provider, "_get_json", fake_get)
    with pytest.raises(OKXMarketDataError, match="incomplete"):
        provider.fetch_ohlcv_range("BTCUSDT", "15m", start, start + timedelta(minutes=30))

def test_okx_history_ignores_unconfirmed_bar_and_then_fails_closed(monkeypatch):
    provider = OKXMarketDataProvider()
    start = datetime(2026, 1, 1, tzinfo=UTC)
    def fake_get(path, params):
        return {"code": "0", "data": [_row(start, "0")]}
    monkeypatch.setattr(provider, "_get_json", fake_get)
    with pytest.raises(OKXMarketDataError, match="incomplete"):
        provider.fetch_ohlcv_range("BTCUSDT", "15m", start, start)

def test_okx_history_rejects_bad_bounds():
    provider = OKXMarketDataProvider()
    start = datetime(2026, 1, 1, 0, 1, tzinfo=UTC)
    with pytest.raises(ValueError, match="align"):
        provider.fetch_ohlcv_range("BTCUSDT", "15m", start, start + timedelta(minutes=15))
    with pytest.raises(ValueError, match="timezone-aware"):
        provider.fetch_ohlcv_range("BTCUSDT", "15m", datetime(2026, 1, 1), start + timedelta(minutes=15))
