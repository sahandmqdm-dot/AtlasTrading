from datetime import UTC, datetime
from unittest.mock import patch

from atlas.market_data.okx import OKXMarketDataProvider


def _candle_row(ts: int) -> list[str]:
    return [str(ts), "100", "102", "99", "101", "10", "10", "1000", "1"]


def test_ohlcv_paginates_up_to_1440_and_returns_unique_chronological_rows():
    base = (int(datetime.now(UTC).timestamp() // 60) - 600) * 60_000
    newest_page = [_candle_row(base + index * 60_000) for index in range(600, 300, -1)]
    older_page = [_candle_row(base + index * 60_000) for index in range(300, 0, -1)]
    provider = OKXMarketDataProvider()
    with patch.object(
        provider,
        "_get_json",
        side_effect=[{"code": "0", "data": newest_page}, {"code": "0", "data": older_page}],
    ) as mocked:
        candles = provider.fetch_ohlcv("BTCUSDT", "1m", limit=600)
    assert len(candles) == 600
    assert candles[0].timestamp == datetime.fromtimestamp((base + 60_000) / 1000, tz=UTC)
    assert candles[-1].timestamp == datetime.fromtimestamp((base + 600 * 60_000) / 1000, tz=UTC)
    assert len({c.timestamp for c in candles}) == 600
    assert mocked.call_count == 2
    assert mocked.call_args_list[1].args[1]["after"] == str(base + 301 * 60_000)


def test_ohlcv_limit_above_1440_is_rejected():
    import pytest

    with pytest.raises(ValueError, match="1 and 1440"):
        OKXMarketDataProvider().fetch_ohlcv("BTCUSDT", "1m", limit=1441)



def test_ohlcv_uses_history_endpoint_for_ranges_older_than_recent_window():
    now_ms = int(datetime.now(UTC).timestamp() * 1000)
    base = now_ms - 7 * 24 * 60 * 60 * 1000
    base -= base % 60_000
    rows = [_candle_row(base + index * 60_000) for index in (1, 0)]
    provider = OKXMarketDataProvider()
    with patch.object(provider, "_get_json", return_value={"code": "0", "data": rows}) as mocked:
        candles = provider.fetch_ohlcv(
            "BTCUSDT", "1m", limit=2,
            start_time_ms=base, end_time_ms=base + 60_000,
        )
    assert len(candles) == 2
    assert mocked.call_count == 1
    assert mocked.call_args.args[0] == "/api/v5/market/history-candles"
    assert mocked.call_args.args[1]["limit"] == "2"
